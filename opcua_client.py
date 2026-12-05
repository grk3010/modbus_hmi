import asyncio
import logging
from asyncua import Client, ua

logger = logging.getLogger(__name__)


class OpcUaClient:
    def __init__(self, settings_ref):
        self.settings = settings_ref
        self.client = None
        self.connected = False
        self._node_cache = {}
        self.data = {
            "pressure": 0.0,
            "temperature": 0.0,
            "running_hours": 0.0,
            "running": False
        }

    def _get_cached_node(self, node_id: str):
        node = self._node_cache.get(node_id)
        if node is None and self.client is not None:
            node = self.client.get_node(node_id)
            self._node_cache[node_id] = node
        return node

    async def _reset_client(self):
        self.connected = False
        self._node_cache.clear()
        if self.client is not None:
            try:
                await self.client.disconnect()
            except Exception:
                pass
            self.client = None

    async def connect_and_poll(self):
        while True:
            ip = (self.settings.get("opcua_ip", "") or "").strip()
            if not ip:
                if self.connected or self.client is not None:
                    await self._reset_client()
                await asyncio.sleep(5.0)
                continue

            url = f"opc.tcp://{ip}:4840"
            if not self.client or self.client.server_url.geturl() != url:
                await self._reset_client()
                self.client = Client(url=url, timeout=3.0)
                username = (self.settings.get("opcua_username", "") or "").strip()
                password = self.settings.get("opcua_password", "") or ""
                if username:
                    self.client.set_user(username)
                    self.client.set_password(password)

            try:
                if not self.connected:
                    await self.client.connect()
                    self.connected = True
                    self._node_cache.clear()

                node_map = [
                    ("pressure", self.settings.get("opcua_node_pressure", ""), 120.5),
                    ("temperature", self.settings.get("opcua_node_temp", ""), 85.2),
                    ("running_hours", self.settings.get("opcua_node_hours", ""), 1234.5),
                    ("running", self.settings.get("opcua_node_state", ""), None),
                ]

                keys_to_read = []
                nodes_to_read = []
                for key, node_id, default_val in node_map:
                    if node_id:
                        keys_to_read.append(key)
                        nodes_to_read.append(self._get_cached_node(node_id))
                    elif default_val is not None:
                        self.data[key] = default_val

                if nodes_to_read:
                    # Single batch RPC read for all configured nodes
                    values = await self.client.read_values(nodes_to_read)
                    for key, val in zip(keys_to_read, values):
                        self.data[key] = val

                await asyncio.sleep(1.0)
            except Exception as e:
                logger.error(f"OPC UA Error: {e}")
                await self._reset_client()
                await asyncio.sleep(5.0)

    async def start_compressor(self):
        if not self.connected or not self.client:
            return False
        start_node = self.settings.get("opcua_node_start", "")
        if not start_node:
            return False
        try:
            node = self._get_cached_node(start_node)
            await node.write_value(ua.DataValue(ua.Variant(True, ua.VariantType.Boolean)))
            return True
        except Exception as e:
            logger.error(f"Failed to start compressor: {e}")
            return False

    async def stop_compressor(self):
        if not self.connected or not self.client:
            return False
        stop_node = self.settings.get("opcua_node_stop", "")
        if not stop_node:
            return False
        try:
            node = self._get_cached_node(stop_node)
            await node.write_value(ua.DataValue(ua.Variant(True, ua.VariantType.Boolean)))
            return True
        except Exception as e:
            logger.error(f"Failed to stop compressor: {e}")
            return False
