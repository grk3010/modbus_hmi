import asyncio
import logging
from pymodbus.client import AsyncModbusTcpClient
import struct
from pycomm3 import CIPDriver, Services
import time

from flow_scaling import (
    DEFAULT_ACCUM_FLOW_RESO_FACTOR,
    ISDU_ACCUM_FLOW_RESO_INDEX,
    accum_resolution_factor,
    parse_isdu_uint8,
)

logging.basicConfig(level=logging.ERROR)
logger = logging.getLogger(__name__)

# Suppress pycomm3 from logging expected connection/service errors during discovery
logging.getLogger('pycomm3').setLevel(logging.CRITICAL)

# Keyence NQ IO-Link Master Modbus register layouts.
# Each master type has a header offset and a fixed block size per port.
MASTER_LAYOUTS = {
    "NQ-EP4L": {"header": 2, "block_size": 16, "max_ports": 4},
    "NQ-MP8L": {"header": 2, "block_size": 16, "max_ports": 8},
}

class ModbusClient:
    def __init__(self, host="127.0.0.1", port=502):
        self.host = host
        self.port = port
        self.client = None
        self.connected = False
        # Each port has 50 words reserved. Port 1 is start_address=0 by default for NQ-EP4L
        self.start_address = 0
        self.words_per_port = 50
        
        # Store latest decoded data for UI (supports 1..16+ ports across multiple masters)
        self.port_data = {i: {} for i in range(1, 17)}
        self.port_raw_data = {i: [] for i in range(1, 17)} # For diagnostic UI
        self.port_status = {i: False for i in range(1, 17)}
        self.master_online = False
        
        # Multi-master tracking
        self.clients = {}          # {master_ip: AsyncModbusTcpClient}
        self.master_status = {}    # {master_ip: bool}
        self._io_locks = {}        # {master_ip: asyncio.Lock}
        self.port_to_master = {}   # {global_port: (master_ip, local_port)}
        
        # Endianness flags
        self.byte_swap = False
        self.word_swap = False

        # Performance cache for sensor layouts (keyed by product_id)
        self._layout_cache = {}
        # Serialize concurrent Modbus TCP read/write transactions on shared client
        self._io_lock = asyncio.Lock()
        # Cached MP-F accumulated-flow resolution (ISDU index 2009) per global port
        self._accum_reso_factor = {}
        self._accum_reso_updated = {}
        self._accum_reso_ttl_s = 30.0

    def _ensure_port_slot(self, port_num: int):
        if port_num not in self.port_data:
            self.port_data[port_num] = {}
        if port_num not in self.port_raw_data:
            self.port_raw_data[port_num] = []
        if port_num not in self.port_status:
            self.port_status[port_num] = False

    def clear_layout_cache(self):
        self._layout_cache.clear()

    def get_accum_flow_resolution(self, port_num: int) -> float:
        """Return the cached index-2009 multiplier, or the IODD default 0.001."""
        try:
            port = int(port_num)
        except (TypeError, ValueError):
            return DEFAULT_ACCUM_FLOW_RESO_FACTOR
        return float(self._accum_reso_factor.get(port, DEFAULT_ACCUM_FLOW_RESO_FACTOR))

    def _resolve_master_for_port(self, port_num: int, hmi_settings: dict | None = None):
        if port_num in self.port_to_master:
            return self.port_to_master[port_num]
        settings_obj = hmi_settings or {}
        for master in self._extract_masters(settings_obj):
            start = master["start_port"]
            if start <= port_num < start + master["ports"]:
                return master["ip"], (port_num - start + 1)
        return self.host, port_num

    async def refresh_accum_flow_resolutions(self, hmi_settings: dict):
        """
        Refresh cached MP-F accumulated-flow resolution from ISDU index 2009.
        Falls back to the IODD default (0.001) when CIP/ISDU is unavailable.
        """
        now = time.monotonic()
        ports_to_read = []
        for port_str, product_id in list(hmi_settings.items()):
            if not str(port_str).isdigit() or not product_id or "MP-F" not in str(product_id):
                continue
            port_num = int(port_str)
            last = self._accum_reso_updated.get(port_num, 0.0)
            if (now - last) < self._accum_reso_ttl_s and port_num in self._accum_reso_factor:
                continue
            ports_to_read.append(port_num)

        if not ports_to_read:
            return

        def _read_ports():
            results = {}
            # Group by master so one CIP session can serve several ports.
            by_master = {}
            for port_num in ports_to_read:
                master_ip, local_port = self._resolve_master_for_port(port_num, hmi_settings)
                by_master.setdefault(master_ip, []).append((port_num, local_port))

            for master_ip, entries in by_master.items():
                try:
                    with CIPDriver(master_ip) as master:
                        for port_num, local_port in entries:
                            try:
                                req_data = ISDU_ACCUM_FLOW_RESO_INDEX.to_bytes(2, byteorder="little") + (0).to_bytes(1, byteorder="big")
                                resp = master.generic_message(
                                    service=0x4B,
                                    class_code=0x85,
                                    instance=0x01,
                                    attribute=local_port,
                                    request_data=req_data,
                                )
                                code = None
                                if resp and not resp.error:
                                    code = parse_isdu_uint8(resp.value)
                                if code in (0, 1, 2, 3):
                                    results[port_num] = accum_resolution_factor(code)
                                else:
                                    results[port_num] = None
                            except Exception as port_e:
                                logger.error(f"ISDU 2009 read failed on {master_ip} port {port_num}: {port_e}")
                                results[port_num] = None
                except Exception as e:
                    logger.error(f"CIP connect failed while reading ISDU 2009 on {master_ip}: {e}")
                    for port_num, _ in entries:
                        results[port_num] = None
            return results

        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(None, _read_ports)
        stamp = time.monotonic()
        for port_num, factor in results.items():
            if factor is not None:
                self._accum_reso_factor[port_num] = factor
            elif port_num not in self._accum_reso_factor:
                self._accum_reso_factor[port_num] = DEFAULT_ACCUM_FLOW_RESO_FACTOR
            # Stamp even on failure so a down master is not hammered every poll.
            self._accum_reso_updated[port_num] = stamp

    @staticmethod
    def get_modbus_layout(master_type, port_num, sensor_map=None):
        """
        Calculate the correct Modbus start address and register count for a given port
        based on the master type's known register layout.
        
        Args:
            master_type: e.g. "NQ-EP4L (4 Ports)" or "NQ-MP8L (8 Ports)"
            port_num: IO-Link port number (1-based)
            sensor_map: optional IODD sensor_map dict to compute exact PDI word count
            
        Returns:
            (address, length) tuple
        """
        # Identify the layout from the master_type string
        layout = None
        for key, val in MASTER_LAYOUTS.items():
            if key in master_type:
                layout = val
                break
        
        if layout is None:
            # Unknown master — fall back to legacy defaults
            return ((port_num - 1) * 50, 50)
        
        address = layout["header"] + (port_num - 1) * layout["block_size"]
        
        # Use IODD sensor map to calculate exact word count, or fall back to full block
        if sensor_map:
            max_bit = max((v["bit_offset"] + v["bit_length"] for v in sensor_map.values()), default=0)
            length = (max_bit + 15) // 16  # ceil division to 16-bit words
        else:
            length = layout["block_size"]
        
        return (address, length)
        
    async def connect(self):
        # If the host changed, tear down the old client so a new one is created
        if self.client is not None and self.client.comm_params.host != self.host:
            self.client.close()
            self.client = None
        if self.client is None:
            self.client = AsyncModbusTcpClient(self.host, port=self.port, timeout=1.5, retries=1)
        self.connected = await self.client.connect()
        if not self.connected:
            logger.error(f"Failed to connect to Modbus Master at {self.host}:{self.port}")
        return self.connected
        
    def disconnect(self):
        if self.connected:
            self.client.close()
            self.connected = False

    async def scan_network(self, base_ip="192.168.1.0/24"):
        """Scans the network for Modbus devices responding on port 502."""
        import ipaddress
        found_devices = []
        
        try:
            if '/' not in base_ip:
                base_ip += '/24'
            network = ipaddress.ip_network(base_ip, strict=False)
            if network.num_addresses > 1024:
                # If the subnet is huge (like /8), restrict to the /24 block of the given IP
                ip_part = base_ip.split('/')[0]
                network = ipaddress.ip_network(f"{ip_part}/24", strict=False)
            test_ips = [str(ip) for ip in network.hosts()]
        except Exception:
            # Fallback if invalid base_ip format
            test_ips = ["127.0.0.1", "192.168.1.100", "192.168.1.101", "10.0.0.100"]
        
        sem = asyncio.Semaphore(20)  # Limit concurrent connections so we don't exhaust file descriptors and overwhelm the network
        
        async def check_ip(ip):
            async with sem:
                try:
                    # Short timeout for scanning
                    client = AsyncModbusTcpClient(ip, port=502, timeout=0.5)
                    connected = await client.connect()
                    if connected:
                        found_devices.append(ip)
                        client.close()
                except Exception:
                    pass
                
        tasks = [check_ip(ip) for ip in test_ips]
        await asyncio.gather(*tasks)
        return found_devices

    async def scan_cip_network(self, broadcast_ip="255.255.255.255", timeout=2.5, local_ip=None):
        """Scans the network for Keyence IO-Link masters using EtherNet/IP CIP ListIdentity."""
        import ipaddress
        import socket
        import time

        def _do_scan():
            PORT = 44818
            # CIP Encapsulation Header for ListIdentity (Command 0x0063)
            list_identity_request = struct.pack(
                '<HHII8sI',
                0x0063,      # Command: ListIdentity
                0x0000,      # Length: 0
                0x00000000,  # Session Handle: 0
                0x00000000,  # Status: 0
                b'\x00'*8,   # Sender Context
                0x00000000   # Options: 0
            )

            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            if local_ip and not str(local_ip).startswith("127."):
                try:
                    sock.bind((local_ip, 0))
                except Exception as bind_e:
                    logger.warning(f"Could not bind CIP discovery socket to {local_ip}: {bind_e}")

            targets = [broadcast_ip]
            if local_ip and broadcast_ip != "255.255.255.255":
                targets.append("255.255.255.255")

            seen_ips = set()
            devices_found = []

            def _send_burst():
                for tgt in targets:
                    try:
                        sock.sendto(list_identity_request, (tgt, PORT))
                    except Exception as send_e:
                        logger.debug(f"CIP sendto {tgt} failed: {send_e}")

            try:
                _send_burst()
                burst2_sent = False
                start_time = time.time()
                while True:
                    elapsed = time.time() - start_time
                    if elapsed >= timeout:
                        break
                    if not burst2_sent and elapsed >= 0.35:
                        _send_burst()
                        burst2_sent = True

                    wait_step = (0.35 - elapsed) if not burst2_sent else (timeout - elapsed)
                    sock.settimeout(max(0.05, wait_step))
                    try:
                        data, addr = sock.recvfrom(1024)
                        if len(data) >= 26:
                            command = struct.unpack('<H', data[0:2])[0]
                            if command == 0x0063:
                                item_count = struct.unpack('<H', data[24:26])[0]
                                offset = 26
                                for _ in range(item_count):
                                    if offset + 4 > len(data):
                                        break
                                    item_type, item_length = struct.unpack('<HH', data[offset:offset+4])
                                    offset += 4
                                    if item_type == 0x000C:
                                        target_data = data[offset:offset+item_length]
                                        if len(target_data) >= 33:
                                            vendor_id = struct.unpack('<H', target_data[18:20])[0]
                                            name_len = target_data[32]
                                            if len(target_data) >= 33 + name_len:
                                                product_name = target_data[33:33+name_len].decode('utf-8', errors='ignore')
                                                dev_ip = addr[0]
                                                if dev_ip not in seen_ips:
                                                    seen_ips.add(dev_ip)
                                                    devices_found.append({
                                                        "ip": dev_ip,
                                                        "product_name": product_name,
                                                        "vendor_id": vendor_id
                                                    })
                                    offset += item_length
                    except socket.timeout:
                        if not burst2_sent:
                            _send_burst()
                            burst2_sent = True
                            continue
                        break
                    except Exception as e:
                        logger.error(f"Error receiving data: {e}")
            finally:
                sock.close()

            devices_found.sort(key=lambda d: ipaddress.IPv4Address(d["ip"]))
            return devices_found

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _do_scan)

    async def discover_connected_sensors(self, ip_address, num_ports=8):
        """
        Connects to the IO-Link master via CIP explicit messaging (EtherNet/IP)
        and queries Class 0x0085 (ISDU) to find the connected sensor's Product ID directly.
        If that fails, falls back to Class 0x0304 Attributes 11 and 12.
        Returns a dictionary mapping port number to {product_id_str, vendor_id, device_id}.
        """
        def _do_discover():
            sensors = {}
            try:
                with CIPDriver(ip_address) as master:
                    for port in range(1, num_ports + 1):
                        try:
                            port_info = {}
                            
                            # First attempt: ISDU Read (Class 0x85) for Product ID (Index 0x0013)
                            # Keyence NQ requires little-endian for the Index (0x13 0x00) and 1 byte sub-index (0x00)
                            req_data = (0x0013).to_bytes(2, byteorder='little') + (0).to_bytes(1, byteorder='big')
                            
                            isdu_resp = master.generic_message(
                                service=0x4B, # ISDU_Read
                                class_code=0x85,
                                instance=0x01,
                                attribute=port,
                                request_data=req_data
                            )
                            
                            if isdu_resp and not isdu_resp.error and isdu_resp.value:
                                product_id_str = isdu_resp.value.decode('utf-8', errors='ignore').strip('\x00')
                                if product_id_str:
                                    port_info["product_id_str"] = product_id_str

                            # Second attempt: Read Vendor ID -> Class 0x0304, Instance = Port, Attribute 11 (0x0B)
                            vendor_resp = master.generic_message(
                                service=Services.get_attribute_single,
                                class_code=0x0304,
                                instance=port,
                                attribute=11
                            )
                            
                            # Read Device ID -> Class 0x0304, Instance = Port, Attribute 12 (0x0C)
                            device_resp = master.generic_message(
                                service=Services.get_attribute_single,
                                class_code=0x0304,
                                instance=port,
                                attribute=12
                            )
                            
                            if vendor_resp and device_resp and vendor_resp.value and device_resp.value:
                                # Convert the bytes to integers (Little Endian)
                                vendor_id = int.from_bytes(vendor_resp.value, byteorder='little')
                                device_id = int.from_bytes(device_resp.value, byteorder='little')
                                
                                if vendor_id != 0 or device_id != 0:
                                    port_info["vendor_id"] = vendor_id
                                    port_info["device_id"] = device_id
                            
                            if port_info:
                                sensors[port] = port_info

                        except Exception as port_e:
                            logger.error(f"Failed to read port {port} via CIP on {ip_address}: {port_e}")
            except Exception as e:
                logger.error(f"Failed to connect to CIP on {ip_address} for discovery: {e}")
                
            return sensors

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _do_discover)

    def decode_payload(self, raw_registers, sensor_map, product_id=None, byte_swap=None, word_swap=None):
        """
        Decodes a list of 16-bit registers returned by Modbus into sensor values
        based on the IODD sensor_map dictionary with layout caching for CM4 efficiency.
        """
        if not raw_registers or not sensor_map:
            return {}

        do_byte_swap = self.byte_swap if byte_swap is None else bool(byte_swap)
        do_word_swap = self.word_swap if word_swap is None else bool(word_swap)

        # Retrieve or compute pre-compiled layout metadata (keyed by product_id when provided)
        cache_key = product_id if product_id is not None else id(sensor_map)
        layout_meta = self._layout_cache.get(cache_key)
        if layout_meta is None:
            max_bit = max([v["bit_offset"] + v["bit_length"] for v in sensor_map.values()]) if sensor_map else 0
            expected_words = (max_bit + 15) // 16
            byte_len = (max_bit + 7) // 8
            # Pre-compile variable decoding parameters
            compiled_vars = []
            for var_name, var_info in sensor_map.items():
                bit_offset = var_info["bit_offset"]
                bit_length = var_info["bit_length"]
                mask = (1 << bit_length) - 1
                is_signed = var_info.get("datatype") == "IntegerT"
                compiled_vars.append((var_name, bit_offset, bit_length, mask, is_signed))
            layout_meta = (expected_words, byte_len, compiled_vars)
            self._layout_cache[cache_key] = layout_meta

        expected_words, byte_len, compiled_vars = layout_meta

        padded_registers = list(raw_registers)
        if len(padded_registers) < expected_words:
            padded_registers.extend([0] * (expected_words - len(padded_registers)))

        # Apply byte/word swaps if configured
        if do_byte_swap or do_word_swap:
            swapped_registers = []
            for reg in padded_registers:
                val = reg
                if do_byte_swap:
                    val = ((val << 8) & 0xFF00) | ((val >> 8) & 0x00FF)
                swapped_registers.append(val)
            
            if do_word_swap:
                for i in range(0, len(swapped_registers) - 1, 2):
                    swapped_registers[i], swapped_registers[i+1] = swapped_registers[i+1], swapped_registers[i]
        else:
            swapped_registers = padded_registers

        payload_bytes = b"".join(struct.pack(">H", reg) for reg in swapped_registers)
        actual_payload_bytes = payload_bytes[:byte_len] if byte_len > 0 else payload_bytes
        payload_int = int.from_bytes(actual_payload_bytes, byteorder='big')

        decoded_data = {}
        for var_name, bit_offset, bit_length, mask, is_signed in compiled_vars:
            shifted = payload_int >> bit_offset
            raw_val = shifted & mask
            if is_signed and (raw_val & (1 << (bit_length - 1))):
                raw_val -= (1 << bit_length)
            decoded_data[var_name] = raw_val

        return decoded_data

    def _reset_connection_on_error(self, mark_offline_ports=None, master_ip=None):
        if master_ip is None:
            self.connected = False
            self.master_online = False
            if self.client:
                try:
                    self.client.close()
                except Exception:
                    pass
                self.client = None
            for ip, cli in list(self.clients.items()):
                try:
                    cli.close()
                except Exception:
                    pass
                self.master_status[ip] = False
            self.clients.clear()
            for p in (mark_offline_ports if mark_offline_ports is not None else list(self.port_status.keys())):
                self.port_status[p] = False
            return

        self.master_status[master_ip] = False
        cli = self.clients.pop(master_ip, None)
        if cli:
            try:
                cli.close()
            except Exception:
                pass
        if master_ip == self.host:
            self.connected = False
            self.client = None
        if mark_offline_ports is not None:
            for p in mark_offline_ports:
                self._ensure_port_slot(p)
                self.port_status[p] = False

    @staticmethod
    def _extract_masters(hmi_settings: dict) -> list[dict]:
        """Builds normalized master descriptors from hmi_settings (supports both multi-master and legacy config)."""
        raw_masters = hmi_settings.get("masters")
        if isinstance(raw_masters, list) and raw_masters:
            masters = []
            cursor = 1
            for idx, entry in enumerate(raw_masters, start=1):
                if not isinstance(entry, dict):
                    continue
                ip = str(entry.get("ip") or "127.0.0.1").strip() or "127.0.0.1"
                mtype = str(entry.get("type") or "NQ-MP8L (8 Ports)")
                ports = int(entry.get("ports") or (4 if ("4" in mtype or "NQ-EP4" in mtype) else 8))
                start_port = int(entry.get("start_port") or cursor)
                masters.append({
                    "id": entry.get("id", idx),
                    "ip": ip,
                    "type": mtype,
                    "ports": ports,
                    "start_port": start_port,
                    "byte_swap": bool(entry.get("byte_swap", hmi_settings.get("byte_swap", False))),
                    "word_swap": bool(entry.get("word_swap", hmi_settings.get("word_swap", False))),
                })
                cursor = start_port + ports
            if masters:
                return masters

        mtype = hmi_settings.get("master_type", "NQ-MP8L (8 Ports)")
        ports = 4 if ("4" in mtype or "NQ-EP4" in mtype) else 8
        return [{
            "id": 1,
            "ip": str(hmi_settings.get("master_ip", "127.0.0.1") or "127.0.0.1").strip(),
            "type": mtype,
            "ports": ports,
            "start_port": 1,
            "byte_swap": bool(hmi_settings.get("byte_swap", False)),
            "word_swap": bool(hmi_settings.get("word_swap", False)),
        }]

    async def _poll_single_master(self, master: dict, hmi_settings: dict, sensor_parser):
        """Polls all configured ports on a single IO-Link master independently."""
        MAX_BULK_WORDS = 120  # Modbus spec allows up to 125 holding registers per read
        ip = master["ip"]
        mtype = master["type"]
        start_port = master["start_port"]
        num_ports = master["ports"]
        m_byte_swap = bool(master.get("byte_swap", self.byte_swap))
        m_word_swap = bool(master.get("word_swap", self.word_swap))
        master_ports = range(start_port, start_port + num_ports)
        lock = self._io_locks.setdefault(ip, asyncio.Lock())

        client = self.clients.get(ip)
        if client is None or not client.connected:
            async with lock:
                client = self.clients.get(ip)
                if client is None:
                    client = AsyncModbusTcpClient(ip, port=self.port, timeout=1.5, retries=1)
                    self.clients[ip] = client
                if not client.connected:
                    ok = await client.connect()
                    if not ok:
                        logger.error(f"Failed to connect to Modbus Master at {ip}:{self.port}")
                        self._reset_connection_on_error(mark_offline_ports=master_ports, master_ip=ip)
                        return

        self.master_status[ip] = True

        # Build list of active configured ports for this master: (global_port, product_id, address, count)
        active_ports = []
        for local_port in range(1, num_ports + 1):
            gp = start_port + local_port - 1
            self._ensure_port_slot(gp)
            product_id = hmi_settings.get(str(gp), "")
            if not product_id:
                self.port_status[gp] = False
                continue
            addr_default, len_default = ModbusClient.get_modbus_layout(mtype, local_port)
            address = int(hmi_settings.get(f"{gp}_modbus_address", addr_default))
            count = int(hmi_settings.get(f"{gp}_modbus_length", len_default))
            if count > 0:
                active_ports.append((gp, product_id, address, count))

        # Sort by Modbus start address and group into contiguous/nearby spans <= MAX_BULK_WORDS
        active_ports.sort(key=lambda item: item[2])
        batches = []
        for entry in active_ports:
            _, _, addr, cnt = entry
            if not batches:
                batches.append([entry])
            else:
                first_addr = batches[-1][0][2]
                prev_end = max(x[2] + x[3] for x in batches[-1])
                new_end = max(prev_end, addr + cnt)
                gap = addr - prev_end
                if (new_end - first_addr) <= MAX_BULK_WORDS and gap <= 16:
                    batches[-1].append(entry)
                else:
                    batches.append([entry])

        for batch in batches:
            if len(batch) > 1:
                start_addr = batch[0][2]
                total_count = max(x[2] + x[3] for x in batch) - start_addr
                try:
                    async with lock:
                        cli = self.clients.get(ip)
                        if not cli:
                            self._reset_connection_on_error(mark_offline_ports=master_ports, master_ip=ip)
                            return
                        response = await cli.read_holding_registers(address=start_addr, count=total_count)
                    if not response.isError() and len(response.registers) >= total_count:
                        regs = response.registers
                        for gp, product_id, address, count in batch:
                            rel = address - start_addr
                            port_regs = regs[rel:rel + count]
                            self.port_raw_data[gp] = port_regs
                            sensor_map = sensor_parser.get_sensor_map(product_id)
                            self.port_data[gp] = self.decode_payload(
                                port_regs,
                                sensor_map,
                                product_id=product_id,
                                byte_swap=m_byte_swap,
                                word_swap=m_word_swap,
                            )
                            self.port_status[gp] = True
                        continue
                except Exception as e:
                    logger.error(f"Exception during bulk Modbus read on {ip} ({start_addr}+{total_count}): {e}")
                    self._reset_connection_on_error(mark_offline_ports=master_ports, master_ip=ip)
                    return

            # Single-port read (or fallback if bulk read returned a Modbus exception)
            for gp, product_id, address, count in batch:
                try:
                    async with lock:
                        cli = self.clients.get(ip)
                        if not cli:
                            self._reset_connection_on_error(mark_offline_ports=master_ports, master_ip=ip)
                            return
                        response = await cli.read_holding_registers(address=address, count=count)
                    if not response.isError():
                        self.port_raw_data[gp] = response.registers
                        sensor_map = sensor_parser.get_sensor_map(product_id)
                        self.port_data[gp] = self.decode_payload(
                            response.registers,
                            sensor_map,
                            product_id=product_id,
                            byte_swap=m_byte_swap,
                            word_swap=m_word_swap,
                        )
                        self.port_status[gp] = True
                    else:
                        self.port_status[gp] = False
                        logger.error(f"Error reading port {gp} on master {ip}")
                except Exception as e:
                    logger.error(f"Exception polling port {gp} on master {ip}: {e}")
                    self._reset_connection_on_error(mark_offline_ports=master_ports, master_ip=ip)
                    return

    async def poll_ports(self, hmi_settings, sensor_parser):
        """
        Continuously polls all configured IO-Link masters concurrently.
        """
        while True:
            try:
                masters = self._extract_masters(hmi_settings)

                # Rebuild logical port -> (master_ip, local_port) mapping
                new_port_map = {}
                active_ips = set()
                for m in masters:
                    ip = m["ip"]
                    active_ips.add(ip)
                    for lp in range(1, m["ports"] + 1):
                        gp = m["start_port"] + lp - 1
                        self._ensure_port_slot(gp)
                        new_port_map[gp] = (ip, lp)
                self.port_to_master = new_port_map

                # Close and prune clients for masters removed from settings
                for stale_ip in list(self.clients.keys()):
                    if stale_ip not in active_ips:
                        self._reset_connection_on_error(master_ip=stale_ip)
                        self.master_status.pop(stale_ip, None)

                is_sim = hmi_settings.get("use_simulation", False)
                if is_sim:
                    self.master_online = True
                    for ip in active_ips:
                        self.master_status[ip] = True
                    await asyncio.sleep(1.0)
                    continue

                self.byte_swap = hmi_settings.get("byte_swap", False)
                self.word_swap = hmi_settings.get("word_swap", False)

                await asyncio.gather(*(self._poll_single_master(m, hmi_settings, sensor_parser) for m in masters))
                await self.refresh_accum_flow_resolutions(hmi_settings)

                self.master_online = any(self.master_status.get(m["ip"], False) for m in masters)
                if masters:
                    self.host = masters[0]["ip"]
                    self.client = self.clients.get(self.host)
                    self.connected = self.master_online

                # If all masters are offline, back off slightly longer before retrying
                await asyncio.sleep(0.5 if self.master_online else 2.0)
            except Exception as loop_e:
                logger.error(f"Unexpected error in Modbus poll loop: {loop_e}")
                self._reset_connection_on_error()
                await asyncio.sleep(2.0)

    async def write_valve(self, port_num: int, state: bool):
        """
        Writes to the IO-Link master's Process Data Out register.
        For the Keyence MP-F, when 'Valve Control Mode' is 'External Input Control',
        Bit 0 = Open Valve, Bit 1 = Close Valve.
        """
        if not isinstance(port_num, int) or port_num < 1:
            logger.error(f"Refusing valve write to out-of-range port: {port_num}")
            return False

        if port_num in self.port_to_master:
            master_ip, local_port = self.port_to_master[port_num]
        else:
            master_ip, local_port = self.host, port_num

        if not (1 <= local_port <= 8):
            logger.error(f"Refusing valve write to out-of-range local port: {local_port} (global {port_num})")
            return False

        cli = self.clients.get(master_ip) or (self.client if master_ip == self.host else None)
        if not cli or not self.master_status.get(master_ip, self.connected):
            return False
            
        # Keyence NQ Modbus mapping for Process Data Out starts at 2049
        address = 2049 + ((local_port - 1) * 16)
        
        # bitOffset 0 (Bit 0) = Valve Open -> Decimal 1
        # bitOffset 1 (Bit 1) = Valve Close -> Decimal 2
        val = 1 if state else 2
        lock = self._io_locks.setdefault(master_ip, self._io_lock)
        
        try:
            async with lock:
                cli = self.clients.get(master_ip) or (self.client if master_ip == self.host else None)
                if not cli:
                    return False
                response = await cli.write_register(address, val)
            return not response.isError()
        except Exception as e:
            logger.error(f"Error writing valve to port {port_num} ({master_ip} P{local_port}): {e}")
            return False

    async def reset_accumulated_flow(self, port_num: int):
        """
        Resets the accumulated flow on Keyence MP-F sensors.
        Sends a CIP explicit message to IO-Link ISDU Index 600, Subindex 0 with value 0.
        """
        if not isinstance(port_num, int) or port_num < 1:
            logger.error(f"Refusing flow reset on out-of-range port: {port_num}")
            return False

        if port_num in self.port_to_master:
            master_ip, local_port = self.port_to_master[port_num]
        else:
            master_ip, local_port = self.host, port_num

        if not (1 <= local_port <= 8):
            logger.error(f"Refusing flow reset on out-of-range local port: {local_port} (global {port_num})")
            return False

        def _do_reset():
            try:
                with CIPDriver(master_ip) as master:
                    # ISDU Write (Service 0x4C)
                    # Index 600 = 0x0258. CIP expects LE: 0x58 0x02
                    # Subindex 0 = 0x00
                    # Data: 0 (1 byte for Accumulated Flow Reset command)
                    req_data = (600).to_bytes(2, byteorder='little') + (0).to_bytes(1, byteorder='big') + (0).to_bytes(1, byteorder='big')
                    
                    resp = master.generic_message(
                        service=0x4C, # ISDU_Write
                        class_code=0x85,
                        instance=0x01,
                        attribute=local_port,
                        request_data=req_data
                    )
                    return resp and not resp.error
            except Exception as e:
                logger.error(f"Failed to reset flow on port {port_num} ({master_ip} P{local_port}) via CIP: {e}")
                return False

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, _do_reset)

if __name__ == "__main__":
    from scripts.parsing.sensor_parser import SensorParser
    # manual test
    parser = SensorParser()
    client = ModbusClient()
    
    # Fake 16-bit registers simulating a Payload for an MP-F. 
    # MP-F80 has Flow at bit_offset 176 (Length 16).
    # This means total bits = 192 (12 words).
    # (192-176-16) = 0 start bit. So it's the very first register.
    fake_registers = [1500] + [0]*49 # First register is 1500 (Flow)
    
    mp_map = parser.get_sensor_map("MP-FR80/MP-FG80/MP-FN80")
    decoded = client.decode_payload(fake_registers, mp_map)
    print("Decoded Fake MP-FN80:", decoded)
