from nicegui import ui, app
import asyncio
import ipaddress
import os
import time
import ifaddr
from shared_state import (
    settings,
    save_settings,
    modbus_client,
    sensor_parser,
    IODD_DIR,
    data_logger,
    get_client_ip,
    check_login_rate_limit,
    verify_config_password,
    set_config_password,
    record_login_failure,
    clear_login_failures,
)
from components import SimulationToggle, HostNetworkToggle, KeyboardInput, NumberInput, IPAddressInput, StorageLocationInput
from utils import generate_qr_svg

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IODD_ABS_DIR = os.path.abspath(IODD_DIR)

@ui.page('/config')
def config_page():
    client = ui.context.client
    if app.storage.user.get('authenticated_until', 0) < time.time():
        with ui.column().classes('w-full h-screen items-center justify-center q-pa-xl bg-[#121212]'):
            ui.label('Configuration Access').classes('text-h4 font-bold text-white q-mb-md')
            password_input = KeyboardInput(label='Password', password=True).classes('w-64').props('dark outlined')
            
            def check_password():
                client_ip = get_client_ip(client)
                remaining = check_login_rate_limit(client_ip)
                if remaining > 0:
                    ui.notify(f'Too many failed attempts. Try again in {int(remaining)}s.', type='negative')
                    return
                if verify_config_password(password_input.value or ''):
                    clear_login_failures(client_ip)
                    app.storage.user['authenticated_until'] = time.time() + 1800  # 30 mins
                    ui.navigate.to('/config')
                else:
                    lock = record_login_failure(client_ip)
                    if lock > 0:
                        ui.notify(f'Locked out for {int(lock)}s after repeated failed logins.', type='negative')
                    else:
                        ui.notify('Incorrect password', type='negative')
                    password_input.value = ''
            
            ui.button('Login', icon='login', on_click=check_password).props('color="primary"').classes('q-mt-md w-64')
        return

    with ui.header().classes('bg-dark text-white items-center q-pa-md shadow-2'):
        ui.button(icon='arrow_back', on_click=lambda: ui.navigate.to('/')).props('flat')
        ui.label('Configuration').classes('text-h5 font-bold')
        ui.space()
        
        def logout():
            app.storage.user['authenticated_until'] = 0
            ui.navigate.to('/')
            
        ui.button('Logout', icon='logout', on_click=logout).props('color="negative" flat').classes('q-mr-sm')
        ui.button('Save', icon='save', on_click=save_settings).props('color="primary"')

    available_sensors = [""] + sensor_parser.get_available_sensors()

    with ui.row().classes('w-full q-pa-md justify-center flex-col md:flex-row md:items-start gap-4 flex-nowrap'):
        with ui.column().classes('w-full md:w-1/2 dashboard-card text-center md:text-left'):
            with ui.row().classes('w-full justify-between items-center'):
                ui.label("IO Link Master Configuration").classes('text-h6')
            
            # Precompute sensor icon relative URLs once per page load (avoids os.path calls every 0.25s binding tick)
            icon_url_cache = {}
            for _pid in available_sensors:
                if _pid:
                    _ic = sensor_parser.get_sensor_icon(_pid)
                    if _ic:
                        icon_url_cache[_pid] = f"/iodd_assets/{os.path.relpath(_ic, IODD_ABS_DIR)}"

            def get_icon_src(pid):
                return icon_url_cache.get(pid, "")

            @ui.refreshable
            def port_mapping_ui():
                master_type = settings.get("master_type", "NQ-MP8L (8 Ports)")
                num_ports = 8 if "8" in master_type else 4
                
                for i in range(1, num_ports + 1):
                    # We pass the loop variable through default arg to capture it
                    def on_setting_change(e, port_num=i):
                        save_settings()
                        port_mapping_ui.refresh()

                    with ui.expansion().classes('w-full bg-dark rounded q-my-sm shadow-2') as exp:
                        with exp.add_slot('header'):
                            with ui.row().classes('w-full items-center justify-between no-wrap'):
                                with ui.row().classes('items-center gap-4'):
                                    ui.label(f"Port {i}").classes('text-bold text-h6 w-16')
                                    
                                    img = ui.image().classes('w-10 h-10 object-contain bg-white rounded shadow-sm')
                                    img.bind_source_from(settings, str(i), backward=get_icon_src)
                                    img.bind_visibility_from(settings, str(i), backward=lambda pid: bool(get_icon_src(pid)))
                                    
                                    sensor_type_label = ui.label().classes('text-subtitle1 text-grey-4')
                                    sensor_type_label.bind_text_from(settings, str(i), backward=lambda type_str: type_str if type_str else "Empty")
                                
                                name_label = ui.label().classes('text-subtitle1 font-bold')
                                name_label.bind_text_from(settings, f"{i}_name")

                        with ui.column().classes('w-full q-pa-md q-gutter-md'):
                            with ui.row().classes('w-full items-center gap-4'):
                                select = ui.select(available_sensors, value=settings.get(str(i), ""), label="Sensor Type").classes('w-64')
                                select.bind_value(settings, str(i))
                                select.on('update:model-value', on_setting_change)
                                
                                name_input = KeyboardInput(label="Sensor Name", placeholder="e.g. Main Line Air").classes('w-64')
                                name_input.bind_value(settings, f"{i}_name")
                                # Explicitly bind to 'blur' or 'keyup.enter' to save without refreshing on every stroke
                                name_input.on('blur', save_settings)
                                name_input.on('keyup.enter', save_settings)

                            with ui.row().classes('w-full items-center gap-4'):
                                addr_input = NumberInput(label="Modbus Address", value=settings.get(f"{i}_modbus_address", (i-1)*50), format="%d").classes('w-32')
                                addr_input.bind_value(settings, f"{i}_modbus_address").on('update:model-value', save_settings)
                                
                                len_input = NumberInput(label="Modbus Length", value=settings.get(f"{i}_modbus_length", 50), format="%d").classes('w-32')
                                len_input.bind_value(settings, f"{i}_modbus_length").on('update:model-value', save_settings)

                            def detect_native_units(pid):
                                units = {"pres": None, "flow": None, "temp": None}
                                if not pid: return units
                                smap = sensor_parser.get_sensor_map(pid)
                                for var in smap.values():
                                    u = var.get("native_unit")
                                    name = var.get("display_name", "").lower()
                                    if u:
                                        if "pressure" in name: units["pres"] = u
                                        elif "flow" in name: units["flow"] = u
                                        elif "temp" in name: units["temp"] = u
                                return units

                            with ui.row().classes('w-full items-center gap-4'):
                                rescale_check = ui.checkbox("Enable Unit Rescaling").bind_value(settings, f"{i}_rescale").on('update:model-value', on_setting_change)
                                
                                native = detect_native_units(settings.get(str(i)))
                                
                                with ui.row().classes('gap-2').bind_visibility_from(settings, f"{i}_rescale"):
                                    def setup_unit_select(label, key, native_unit):
                                        current = settings.get(key)
                                        if not current and native_unit:
                                            settings[key] = native_unit
                                        
                                        s = ui.select(['kPa', 'MPa', 'psi', 'bar', 'L/min', 'CFM', '°C', '°F'], label=label).classes('w-32')
                                        s.bind_value(settings, key).on('update:model-value', save_settings)
                                        if native_unit:
                                            s.props(f'suffix="({native_unit})"')
                                            s.tooltip(f"Auto-detected native unit: {native_unit}")
                                        return s

                                    setup_unit_select("Scale From (Pres)", f"{i}_scale_from_pres", native["pres"])
                                    setup_unit_select("Scale From (Flow)", f"{i}_scale_from_flow", native["flow"])
                                    setup_unit_select("Scale From (Temp)", f"{i}_scale_from_temp", native["temp"])

            ui.separator().classes('w-full q-my-md')

            with ui.row().classes('w-full items-center justify-between q-mb-md q-pa-md bg-black/30 rounded border border-gray-700'):
                with ui.column().classes('gap-1'):
                    ui.label("Host IO-Link Master via Local Connection").classes('text-lg font-bold')
                    ui.label("Configures eth0 as a DHCP server temporarily.").classes('text-sm text-grey-4')
                    
                    with ui.row().classes('items-center gap-2 q-mt-sm'):
                        ui.label("Host IP Address:").classes('text-subtitle2 font-bold')
                        host_ip_input = IPAddressInput(label="Host IP", value=settings.get("host_ip", "172.16.1.1")).classes('w-32')
                        host_ip_input.props('dense outlined')
                        host_ip_input.bind_value(settings, "host_ip")
                        host_ip_input.on('update:model-value', save_settings)

                async def toggle_local_host(state):
                    ip_to_use = (settings.get("host_ip", "172.16.1.1") or "").strip()
                    if state:
                        try:
                            ipaddress.IPv4Address(ip_to_use)
                        except ValueError:
                            ui.notify(f"Invalid IPv4 address: '{ip_to_use}'", type="negative")
                            host_toggle.state = False
                            host_toggle._update_appearance()
                            return
                    settings["host_local_network"] = state
                    save_settings()
                    
                    host_toggle.set_processing(True)
                    try:
                        if state:
                            ui.notify(f"Configuring eth0 as DHCP Server ({ip_to_use})...", type="info", timeout=3000)
                            script_path = os.path.join(PROJECT_ROOT, "scripts", "enable_local_host.sh")
                            process = await asyncio.create_subprocess_exec("sudo", "bash", script_path, ip_to_use)
                            await process.communicate()
                            if process.returncode == 0:
                                ui.notify("eth0 configured successfully.", type="positive")
                            else:
                                ui.notify(f"Failed to configure eth0: process returned {process.returncode}", type="negative")
                        else:
                            ui.notify("Reverting eth0 to automatic DHCP client...", type="info", timeout=3000)
                            script_path = os.path.join(PROJECT_ROOT, "scripts", "disable_local_host.sh")
                            process = await asyncio.create_subprocess_exec("sudo", "bash", script_path)
                            await process.communicate()
                            if process.returncode == 0:
                                ui.notify("eth0 reverted successfully.", type="positive")
                            else:
                                ui.notify(f"Failed to revert eth0: process returned {process.returncode}", type="negative")
                    except Exception as err:
                        ui.notify(f"Error changing network state: {err}", type="negative")
                    finally:
                        host_toggle.set_processing(False)

                host_toggle = HostNetworkToggle(initial_state=settings.get("host_local_network", False), on_change=toggle_local_host)

            with ui.row().classes('w-full items-center justify-between'):
                ip_label = ui.label()
                ip_label.bind_text_from(settings, 'master_ip', backward=lambda ip: f"Current Master IP: {ip if ip else '127.0.0.1'}")
                
                def get_network_interfaces():
                    interfaces = []
                    try:
                        for adapter in ifaddr.get_adapters():
                            for ip in adapter.ips:
                                if isinstance(ip.ip, str):
                                    interfaces.append({
                                        "iface": adapter.nice_name,
                                        "ip": f"{ip.ip}/{ip.network_prefix}",
                                    })
                    except Exception:
                        pass
                    if not interfaces:
                        interfaces.append({"iface": "localhost", "ip": "127.0.0.1/8"})
                    return interfaces

                def prompt_scan_network():
                    interfaces = get_network_interfaces()
                    options = {iface['ip']: f"{iface['iface']} ({iface['ip']})" for iface in interfaces}
                    
                    with ui.dialog() as dialog, ui.card().classes('w-96'):
                        ui.label("Select Network Interface to Scan").classes('text-h6 font-bold q-mb-md')
                        selected_iface = ui.select(options, value=list(options.keys())[0], label="Interface").classes('w-full q-mb-md')
                        
                        async def perform_scan():
                            dialog.close()
                            subnet = selected_iface.value
                            ui.notify(f"Scanning {subnet} for IO-Link Masters...", type="info")
                            
                            import ipaddress
                            try:
                                net = ipaddress.IPv4Network(subnet, strict=False)
                                broadcast_ip = str(net.broadcast_address)
                            except Exception:
                                broadcast_ip = "255.255.255.255"
                                
                            devices = await modbus_client.scan_cip_network(broadcast_ip=broadcast_ip)
                            if devices:
                                dev = devices[0]
                                settings["master_ip"] = dev["ip"]
                                
                                num_ports = 8
                                if "NQ-EP4" in dev["product_name"]:
                                    settings["master_type"] = "NQ-EP4L (4 Ports)"
                                    num_ports = 4
                                elif "NQ-MP8" in dev["product_name"]:
                                    settings["master_type"] = "NQ-MP8L (8 Ports)"
                                    num_ports = 8
                                else:
                                    settings["master_type"] = "NQ-MP8L (8 Ports)"
                                    
                                ui.notify(f"Found {dev['product_name']} at {dev['ip']}. Querying ports...", type="info")
                                
                                # Query the master for connected sensors
                                discovered_sensors = await modbus_client.discover_connected_sensors(dev["ip"], num_ports=num_ports)
                                
                                sensors_mapped = 0
                                available = sensor_parser.get_available_sensors()
                                master_type = settings["master_type"]
                                
                                for port, info in discovered_sensors.items():
                                    prod_id_str = info.get("product_id_str")
                                    vid = info.get("vendor_id")
                                    did = info.get("device_id")
                                    
                                    mapped_id = None
                                    if prod_id_str and prod_id_str in available:
                                        mapped_id = prod_id_str
                                    else:
                                        mapped_id = sensor_parser.get_product_by_id(vid, did)
                                        
                                    if mapped_id:
                                        settings[str(port)] = mapped_id
                                        sensors_mapped += 1
                                        
                                        # Auto-calculate Modbus address and length from master layout + IODD
                                        s_map = sensor_parser.get_sensor_map(mapped_id)
                                        from modbus_client import ModbusClient
                                        addr, length = ModbusClient.get_modbus_layout(master_type, port, s_map)
                                        settings[f"{port}_modbus_address"] = addr
                                        settings[f"{port}_modbus_length"] = length
                                
                                ui.notify(f"Discovery complete. Auto-mapped {sensors_mapped} sensors.", type="positive")
                                save_settings()
                                port_mapping_ui.refresh()
                            else:
                                ui.notify("No masters found via auto-discovery.", type="warning")
                        
                        with ui.row().classes('w-full justify-end q-mt-md gap-4'):
                            ui.button("Cancel", on_click=dialog.close).props('flat')
                            ui.button("Scan", on_click=perform_scan).props('color="primary"')
                            
                    dialog.open()

                def prompt_manual_ip():
                    with ui.dialog() as dialog, ui.card():
                        ui.label("Enter Master IP Address")
                        ip_input = ui.input(value=settings.get("master_ip", "192.168.1.100"))
                        
                        def set_ip():
                            settings["master_ip"] = ip_input.value
                            ui.notify(f"IP Set to {ip_input.value}")
                            dialog.close()
                            port_mapping_ui.refresh()
                        
                        ui.button("Save", on_click=set_ip)
                    dialog.open()

                with ui.row():
                    ui.button(icon='search', on_click=prompt_scan_network).props('flat round')
                    ui.button(icon='edit', on_click=prompt_manual_ip).props('flat round')

            master_options = ["NQ-MP8L (8 Ports)", "NQ-EP4L (4 Ports)"]
            
            def get_master_icon(mtype):
                if not mtype:
                    return ""
                if "NQ-EP4L" in mtype:
                    return "/iodd_assets/extracted_NQ-EP4L_EDS_208/NQ-EP4L_EDS_208/Keyence_NQEP4L.ico"
                if "NQ-MP8L" in mtype:
                    return "/iodd_assets/extracted_NQ-MP8L_EDS_208/NQ-MP8L_EDS_208/Keyence_NQMP8L.ico"
                return ""

            with ui.row().classes('items-center gap-4'):
                master_img = ui.image().classes('w-12 h-12 object-contain bg-white rounded shadow-sm')
                master_img.bind_source_from(settings, "master_type", backward=get_master_icon)
                
                master_select = ui.select(master_options, value=settings.get("master_type", "NQ-MP8L (8 Ports)"), label="Master Type", on_change=port_mapping_ui.refresh)
                master_select.bind_value(settings, "master_type")
                
            with ui.row().classes('items-center gap-4 q-mt-sm'):
                temp_u = ui.select(['°C', '°F'], value=settings.get("global_temp_unit", "°C"), label="Global Temp Unit", on_change=port_mapping_ui.refresh).classes('w-32')
                temp_u.bind_value(settings, "global_temp_unit")
                
                pres_u = ui.select(['kPa', 'MPa', 'psi', 'bar'], value=settings.get("global_pres_unit", "kPa"), label="Global Pres Unit", on_change=port_mapping_ui.refresh).classes('w-32')
                pres_u.bind_value(settings, "global_pres_unit")
                
                flow_u = ui.select(['L/min', 'CFM'], value=settings.get("global_flow_unit", "L/min"), label="Global Flow Unit", on_change=port_mapping_ui.refresh).classes('w-32')
                flow_u.bind_value(settings, "global_flow_unit")
                
            with ui.row().classes('items-center gap-6 q-mt-md'):
                ui.label("Endianness (Swaps):").classes('text-grey-4 text-sm')
                ui.checkbox("Byte Swap").bind_value(settings, "byte_swap").on('update:model-value', save_settings).props('dense')
                ui.checkbox("Word Swap").bind_value(settings, "word_swap").on('update:model-value', save_settings).props('dense')
            
            ui.separator().classes('q-my-md')
            port_mapping_ui()
            
        with ui.column().classes('w-full md:w-1/3 dashboard-card items-center'):
            ui.label("System Settings").classes('text-h6')

            with ui.expansion('Security Settings', icon='security').classes('w-full bg-dark rounded q-my-sm'):
                pw_input = KeyboardInput(label="New Config Password", password=True, value='').classes('w-full')

                def update_config_pw():
                    new_pw = (pw_input.value or '').strip()
                    if len(new_pw) < 4:
                        ui.notify("Password must be at least 4 characters.", type="warning")
                        return
                    set_config_password(new_pw)
                    save_settings(notify=False)
                    pw_input.value = ''
                    ui.notify("Configuration password updated (salted hash stored).", type="positive")

                ui.button("Update Password", icon="key", on_click=update_config_pw).props('color=primary dense').classes('w-full q-mt-sm')

            with ui.expansion('Dashboard Slot Mapping', icon='dashboard').classes('w-full bg-dark rounded q-my-sm'):
                ui.label("Manually assign physical ports to dashboard locations:").classes('text-xs text-grey-4 mb-2')
                
                port_options = {"Auto": "Auto Tracking"}
                for p_idx in range(1, 9):
                    port_options[str(p_idx)] = f"Port {p_idx}"
                
                slots = [
                    ("slot_gp1", "Wet Air (GP-M)"),
                    ("slot_gp2", "Dry Air (GP-M)"),
                    ("slot_mp1", "Outlet 1 (MP-F)"),
                    ("slot_mp2", "Outlet 2 (MP-F)"),
                    ("slot_mp3", "Outlet 3 (MP-F)"),
                ]
                
                for key, label in slots:
                    ui.select(port_options, value=settings.get(key, "Auto"), label=label).classes('w-full').bind_value(settings, key).on('update:model-value', save_settings)

            with ui.expansion('Data Logging Settings', icon='save').classes('w-full bg-dark rounded q-my-sm'):
                ui.checkbox("Enable Local Logging").bind_value(settings, "enable_logging").on('update:model-value', save_settings)
                ui.number("Logging Interval (s)", value=10.0, format="%.1f").bind_value(settings, "logging_interval").on('update:model-value', save_settings)
                ui.number("Data Retention (days)", value=7.0, format="%.1f").bind_value(settings, "data_retention_days").on('update:model-value', save_settings)

                db_path_input = StorageLocationInput(label="Database Storage Directory", placeholder="Click to browse folders...", value=settings.get("db_storage_path", "")).classes('w-full q-mt-sm')
                
                def on_db_path_change(e=None):
                    new_path = db_path_input.value.strip() if db_path_input.value else ""
                    old_path = settings.get("db_storage_path", "")
                    if new_path == old_path:
                        return
                        
                    settings["db_storage_path"] = new_path
                    save_settings()
                    
                    with ui.dialog() as dialog, ui.card():
                        dialog.on('hide', dialog.delete)
                        ui.label("Database Location Updated").classes('text-h6 font-bold')
                        ui.label(f"Target directory: {new_path if new_path else 'Default (./)'}").classes('text-sm text-grey-4 q-mb-md')
                        ui.label("Would you like to move your existing historical database records to the new location to preserve past charts?").classes('text-sm')
                        
                        with ui.row().classes('w-full justify-end q-mt-md gap-2'):
                            async def do_migrate(should_migrate):
                                ui.notify("Applying database location..." if not should_migrate else "Migrating database in background...", type="info")
                                await data_logger.update_db_path_async(new_path, migrate=should_migrate)
                                ui.notify("Database path applied successfully.", type="positive")
                                dialog.close()
                                
                            ui.button("No, start fresh", on_click=lambda: do_migrate(False)).props('flat color=warning')
                            ui.button("Yes, move data", on_click=lambda: do_migrate(True)).props('color=primary')
                    dialog.open()
                    
                db_path_input.on_value_change(on_db_path_change)

                def confirm_reset():
                    with ui.dialog() as dialog, ui.card():
                        dialog.on('hide', dialog.delete)
                        ui.label("Are you sure you want to delete all historical sensor data? This cannot be undone.").classes('text-red font-bold q-mb-md')
                        with ui.row().classes('w-full justify-end q-mt-md gap-4'):
                            ui.button("Cancel", on_click=dialog.close).props('flat')
                            async def do_reset():
                                ui.notify("Clearing and vacuuming database...", type="info")
                                ok = await data_logger.clear_database_async()
                                if ok:
                                    ui.notify("Database cleared successfully.", type="positive")
                                else:
                                    ui.notify("Failed to clear database.", type="negative")
                                dialog.close()
                            ui.button("Reset Database", color='red', on_click=do_reset)
                    dialog.open()
                
                ui.button("Reset Database", color='red', icon='delete_forever', on_click=confirm_reset).classes('q-mt-md')

            with ui.expansion('OPC-UA Compressor Settings', icon='settings_input_component').classes('w-full bg-dark rounded q-my-sm'):
                KeyboardInput(label="OPC-UA Server IP").classes('w-full').bind_value(settings, "opcua_ip").on('update:model-value', save_settings)
                KeyboardInput(label="Pressure Node ID").classes('w-full').bind_value(settings, "opcua_node_pressure").on('update:model-value', save_settings)
                KeyboardInput(label="Temp Node ID").classes('w-full').bind_value(settings, "opcua_node_temp").on('update:model-value', save_settings)
                KeyboardInput(label="Hours Node ID").classes('w-full').bind_value(settings, "opcua_node_hours").on('update:model-value', save_settings)
                KeyboardInput(label="State Node ID").classes('w-full').bind_value(settings, "opcua_node_state").on('update:model-value', save_settings)
                KeyboardInput(label="Start Node ID").classes('w-full').bind_value(settings, "opcua_node_start").on('update:model-value', save_settings)
                KeyboardInput(label="Stop Node ID").classes('w-full').bind_value(settings, "opcua_node_stop").on('update:model-value', save_settings)

            with ui.expansion('Raw Data Diagnostic', icon='query_stats').classes('w-full bg-dark rounded q-my-sm') as diag_exp:
                ui.label("Latest raw registers (Hex):").classes('text-xs text-grey-4 mb-2')
                
                # Update loop for raw data (runs only while expansion is open, with diff-checking)
                raw_labels = {}
                for p_idx in range(1, 9):
                    with ui.row().classes('w-full items-center gap-2 no-wrap'):
                        ui.label(f"P{p_idx}:").classes('text-bold w-6 text-xs')
                        raw_labels[p_idx] = ui.label("[]").classes('font-mono text-xs truncate flex-1 overflow-hidden')
                
                def update_diagnostics():
                    if not diag_exp.value:
                        return
                    for p_idx, label in raw_labels.items():
                        regs = modbus_client.port_raw_data.get(p_idx, [])
                        new_txt = (" ".join([f"{r:04X}" for r in regs[:6]]) + ("..." if len(regs) > 6 else "")) if regs else "No data"
                        if label.text != new_txt:
                            label.set_text(new_txt)
                
                ui.timer(1.0, update_diagnostics)

            with ui.expansion('System Updates', icon='system_update').classes('w-full bg-dark rounded q-my-sm'):

                def get_current_version():
                    try:
                        version_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'VERSION')
                        with open(version_file) as f:
                            return f.read().strip()
                    except Exception:
                        return 'unknown'

                with ui.row().classes('w-full items-center justify-between'):
                    ui.label("Current Version").classes('text-grey-4')
                    version_label = ui.label(get_current_version()).classes('font-mono font-bold text-primary')
                
                update_status = ui.label('').classes('text-xs text-grey-4 w-full')
                update_log = ui.textarea().props('dark outlined readonly autogrow').classes('w-full font-mono text-xs hidden')

                async def run_update_script(tarball_path=None):
                    """Run update_dashboard.sh with optional tarball path for offline updates."""
                    update_status.set_text('Applying update...')
                    update_log.classes(remove='hidden')
                    update_log.value = 'Starting update...\n'
                    try:
                        app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                        script = os.path.join(app_dir, 'update_dashboard.sh')
                        cmd = ['bash', script]
                        if tarball_path:
                            cmd.append(tarball_path)
                        proc = await asyncio.create_subprocess_exec(
                            *cmd,
                            cwd=app_dir,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.STDOUT
                        )
                        lines = []
                        while True:
                            line = await proc.stdout.readline()
                            if not line:
                                break
                            lines.append(line.decode(errors='replace'))
                            update_log.value = ''.join(lines)
                        await proc.wait()
                        if proc.returncode == 0:
                            version_label.set_text(get_current_version())
                            update_status.set_text('Update applied successfully! Restarting service...')
                            ui.notify('Update complete! Service is restarting...', type='positive')
                        else:
                            update_status.set_text('Update failed. Check log below.')
                            ui.notify('Update failed.', type='negative')
                    except Exception as e:
                        update_status.set_text(f'Error: {e}')

                async def check_for_updates():
                    update_status.set_text('Checking...')
                    update_log.classes(remove='hidden')
                    update_log.value = ''
                    try:
                        app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                        proc = await asyncio.create_subprocess_exec(
                            'git', 'fetch', '--all',
                            cwd=app_dir,
                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
                        )
                        _, fetch_err = await proc.communicate()
                        if proc.returncode != 0:
                            update_status.set_text('Failed to reach remote repository.')
                            update_log.value = fetch_err.decode(errors='replace')
                            ui.notify('Could not reach GitHub remote.', type='negative')
                            return

                        proc_local = await asyncio.create_subprocess_exec(
                            'git', 'rev-parse', 'HEAD',
                            cwd=app_dir,
                            stdout=asyncio.subprocess.PIPE
                        )
                        local_out, _ = await proc_local.communicate()
                        local_hash = local_out.decode().strip()[:8]

                        proc_remote = await asyncio.create_subprocess_exec(
                            'git', 'rev-parse', '@{u}',
                            cwd=app_dir,
                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
                        )
                        remote_out, remote_err = await proc_remote.communicate()
                        remote_hash = remote_out.decode().strip()[:8]

                        if proc_remote.returncode != 0:
                            update_status.set_text('No upstream configured. Push to a remote first.')
                            update_log.value = remote_err.decode(errors='replace')
                        elif local_hash == remote_hash:
                            update_status.set_text(f'Up to date ({local_hash})')
                            update_log.value = f'Local HEAD ({local_hash}) matches remote origin/main ({remote_hash}).'
                            ui.notify('Already up to date!', type='positive')
                        else:
                            # Show commit log of incoming changes
                            proc_log = await asyncio.create_subprocess_exec(
                                'git', 'log', '--oneline', 'HEAD..@{u}',
                                cwd=app_dir,
                                stdout=asyncio.subprocess.PIPE
                            )
                            log_out, _ = await proc_log.communicate()
                            update_status.set_text(f'Update available: {local_hash} → {remote_hash}')
                            update_log.value = f"Incoming commits:\n{log_out.decode(errors='replace')}"
                            ui.notify('Update available!', type='info')
                    except Exception as e:
                        update_status.set_text(f'Error: {e}')

                async def handle_offline_upload(e):
                    """Handle uploaded .tar.gz file for offline update (supports NiceGUI 3.x e.file and legacy e.content)."""
                    import tempfile
                    if hasattr(e, 'file') and e.file is not None:
                        fname = os.path.basename(e.file.name)
                        tmp_path = os.path.join(tempfile.gettempdir(), fname)
                        await e.file.save(tmp_path)
                    else:
                        fname = os.path.basename(e.name)
                        tmp_path = os.path.join(tempfile.gettempdir(), fname)
                        with open(tmp_path, 'wb') as f:
                            f.write(e.content.read())
                    ui.notify(f'Uploaded {fname}. Applying update...', type='info')
                    await run_update_script(tarball_path=tmp_path)

                import asyncio
                with ui.row().classes('w-full justify-end gap-2 q-mt-md'):
                    ui.button('Check for Updates', icon='refresh', on_click=check_for_updates).props('flat color=primary')
                    ui.button('Pull Latest', icon='download', on_click=lambda: run_update_script()).props('color=primary')

                ui.separator().classes('q-my-sm')
                ui.label('Offline Update').classes('text-xs text-grey-4 font-bold uppercase')
                ui.upload(on_upload=handle_offline_upload, label='Select update file (.tar.gz)', auto_upload=True).props('accept=".tar.gz,.tgz" flat bordered').classes('w-full')

            ui.label("Simulation Mode").classes('text-subtitle1 q-mt-sm font-bold text-grey')
            SimulationToggle(initial_state=settings.get("use_simulation", False))
            ui.separator().classes('w-full q-my-md')
            
            async def handle_upload(e):
                # Basic upload handler (supports NiceGUI 3.x e.file and legacy e.content)
                os.makedirs(IODD_DIR, exist_ok=True)
                if hasattr(e, 'file') and e.file is not None:
                    fname = os.path.basename(e.file.name)
                    file_path = os.path.join(IODD_DIR, fname)
                    await e.file.save(file_path)
                else:
                    fname = os.path.basename(e.name)
                    file_path = os.path.join(IODD_DIR, fname)
                    with open(file_path, 'wb') as f:
                        f.write(e.content.read())
                ui.notify(f"Uploaded {fname}. Parsing IODD archive...")
                def _reload_iodd():
                    sensor_parser._extract_all()
                    sensor_parser._parse_all()
                await asyncio.to_thread(_reload_iodd)
                modbus_client.clear_layout_cache()
                # Reload page to refresh select options
                ui.navigate.to('/config')

            ui.upload(on_upload=handle_upload, label="Upload IODD Zip").classes('w-full max-w-sm')
            ui.separator().classes('w-full q-my-md')
            ui.label("Remote Access").classes('text-h6')
            
            # Use the existing get_network_interfaces to find the actual IP
            interfaces = get_network_interfaces()
            
            wlan_iface = next((i for i in interfaces if "wlan" in i["iface"]), None)
            default_ip = "127.0.0.1"
            
            if wlan_iface:
                default_ip = wlan_iface["ip"].split("/")[0]
            else:
                for iface in interfaces:
                    if iface["ip"].startswith("127."):
                        continue
                    default_ip = iface["ip"].split("/")[0]
                    break

            # Deduplicate by interface name and ip
            ip_options = {}
            for iface in interfaces:
                ip_addr = iface["ip"].split("/")[0]
                ip_options[ip_addr] = f'{iface["iface"]} ({ip_addr})'
                
            remote_ip = ui.select(ip_options, value=default_ip, label="Select Network Interface").classes('w-full')

            @ui.refreshable
            def render_qr():
                current_ip = remote_ip.value
                url_target = f"http://{current_ip}:8080"
                qr_svg = generate_qr_svg(url_target, size=150)
                ui.html(qr_svg, sanitize=False)
                ui.label(url_target).classes('text-subtitle1 text-grey font-mono q-mt-sm')

            remote_ip.on('update:model-value', render_qr.refresh)
            # Render initially
            render_qr()

            ui.separator().classes('w-full q-my-md')
            ui.label("System Control").classes('text-h6')

            async def _graceful_session_restart():
                """Gracefully close Chromium before exiting labwc so Chromium never records a crash."""
                import asyncio
                try:
                    proc = await asyncio.create_subprocess_exec(
                        "pkill", "-TERM", "-f", "/usr/lib/chromium/chromium"
                    )
                    await proc.wait()
                    await asyncio.sleep(0.5)
                except Exception:
                    pass
                # Ask labwc to exit cleanly; fall back to pkill if needed
                proc_exit = await asyncio.create_subprocess_exec("labwc", "-e")
                await proc_exit.wait()
                await asyncio.sleep(0.2)
                await asyncio.create_subprocess_exec("pkill", "-TERM", "labwc")

            async def exit_to_desktop():
                ui.notify("Switching to Full Desktop...", type='info')
                try:
                    # Create trigger for .profile to skip kiosk and launch full desktop
                    no_kiosk_path = "/home/pi/.no_kiosk"
                    with open(no_kiosk_path, 'w') as f:
                        f.write('1')

                    await _graceful_session_restart()
                except Exception as e:
                    ui.notify(f"Error: {e}", type='negative')

            async def enter_kiosk_mode():
                ui.notify("Entering Kiosk Mode...", type='info')
                try:
                    # Remove trigger to ensure .profile launches kiosk
                    no_kiosk_path = "/home/pi/.no_kiosk"
                    if os.path.exists(no_kiosk_path):
                        os.remove(no_kiosk_path)

                    await _graceful_session_restart()
                except Exception as e:
                    ui.notify(f"Error: {e}", type='negative')

            with ui.row().classes('w-full gap-2'):
                ui.button("Exit to Desktop", icon="logout", on_click=exit_to_desktop).props('color=negative').classes('flex-1')
                ui.button("Start Kiosk Mode", icon="fullscreen", on_click=enter_kiosk_mode).props('color=primary').classes('flex-1')
