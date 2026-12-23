import os
import time
from nicegui import ui, app
from shared_state import (
    settings,
    modbus_client,
    sensor_parser,
    IODD_DIR,
    get_effective_units,
    apply_unit_scaling,
    save_settings,
    can_control_hardware,
    get_client_ip,
    check_login_rate_limit,
    verify_config_password,
    record_login_failure,
    clear_login_failures,
    get_total_ports,
)
from components import ValveToggle, GaugeSettingsDialog, KeyboardInput
from flow_scaling import (
    apply_accum_resolution,
    format_total_flow,
    simulate_raw_flow_total,
    volume_unit_for_flow_unit,
)

@ui.page('/sensor/{port_id}')
def sensor_page(port_id: str):
    client = ui.context.client
    ui.add_css('''
    .text-gauge-color { color: var(--gauge-color) !important; }
    ''')

    # Validate port_id strictly (prevents crashes & out-of-range Modbus register calculations)
    max_ports = get_total_ports()
    if not port_id.isdigit() or not (1 <= int(port_id) <= max_ports):
        with ui.header().classes('bg-dark text-white items-center q-pa-md shadow-2'):
            ui.button(icon='arrow_back', on_click=lambda: ui.navigate.to('/')).props('flat')
            ui.label('Invalid Port').classes('text-h5 font-bold')
        with ui.column().classes('w-full items-center q-pa-xl'):
            ui.label(f"Port '{port_id}' is out of range (valid ports: 1–{max_ports}).").classes('text-h6 text-red-400')
            ui.button('Back to Dashboard', icon='home', on_click=lambda: ui.navigate.to('/')).props('color=primary').classes('q-mt-md')
        return

    port_num = int(port_id)
    sensor_type = settings.get(str(port_num), "")
    custom_name = settings.get(f"{port_num}_name", "")
    display_title = custom_name if custom_name else f"Port {port_num}"

    def open_unlock_dialog():
        with ui.dialog() as dlg, ui.card().classes('w-80 bg-[#1a1c1e] text-white border-2 border-primary'):
            dlg.on('hide', dlg.delete)
            ui.label('Operator Authentication').classes('text-h6 font-bold text-primary')
            ui.label('Sign in to control valves, reset flow, or change sensor settings remotely.').classes('text-xs text-grey-4')
            pw = KeyboardInput(label='Password', password=True).classes('w-full q-mt-sm').props('dark outlined')

            def do_unlock():
                ip = get_client_ip(client)
                wait_s = check_login_rate_limit(ip)
                if wait_s > 0:
                    ui.notify(f'Too many failed attempts. Try again in {int(wait_s)}s.', type='negative')
                    return
                if verify_config_password(pw.value or ''):
                    clear_login_failures(ip)
                    app.storage.user['authenticated_until'] = time.time() + 1800
                    dlg.close()
                    ui.navigate.to(f'/sensor/{port_num}')
                else:
                    lock = record_login_failure(ip)
                    if lock > 0:
                        ui.notify(f'Locked out for {int(lock)}s after repeated failures.', type='negative')
                    else:
                        ui.notify('Incorrect password', type='negative')
                    pw.value = ''

            with ui.row().classes('w-full justify-end gap-2 q-mt-md'):
                ui.button('Cancel', on_click=dlg.close).props('flat text-grey')
                ui.button('Unlock', on_click=do_unlock).props('color=primary')
        dlg.open()

    def _is_authorized():
        return can_control_hardware(client)

    with ui.header().classes('bg-dark text-white items-center q-pa-md shadow-2'):
        ui.button(icon='arrow_back', on_click=lambda: ui.navigate.to('/')).props('flat')
        ui.label(display_title).classes('text-h5 font-bold')
        ui.space()
        with ui.row().classes('items-center gap-2'):
            sensor_status_icon = ui.image('/iodd_assets/assets/disconnected.png').classes('w-6 h-6 object-contain')
            sensor_status_lbl = ui.label('Sensor Disconnected').classes('text-subtitle1 text-grey')

    if not sensor_type:
        with ui.column().classes('w-full items-center q-pa-xl'):
            ui.label("No sensor configured for this port.").classes('text-h5 text-grey q-ma-xl')
        return

    pic_path = sensor_parser.get_sensor_pic(sensor_type)
    icon_path = sensor_parser.get_sensor_icon(sensor_type)
    img_src = pic_path if pic_path else icon_path
    
    with ui.column().classes('w-full items-center q-pa-md'):
        if not _is_authorized():
            with ui.row().classes('w-full max-w-4xl items-center justify-between bg-amber-900/40 text-amber-200 px-4 py-2 rounded border border-amber-700'):
                with ui.row().classes('items-center gap-2'):
                    ui.icon('lock', size='sm')
                    ui.label('Remote Read-Only Mode — Sign in to toggle valves or change settings.').classes('text-sm')
                ui.button('Unlock', icon='lock_open', on_click=open_unlock_dialog).props('dense color=amber text-color=black')

        # Dashboard display container for this sensor
        data_card = ui.card().classes('dashboard-card w-full max-w-4xl q-mt-md items-center overflow-hidden')
        
        elements = {}
        
        async def reset_flow(port):
            if not _is_authorized():
                open_unlock_dialog()
                return
            with ui.dialog() as dialog, ui.card():
                dialog.on('hide', dialog.delete)
                ui.label('Reset total flow?').classes('text-h6')
                ui.label('This will zero out the integrated flow for this sensor.').classes('text-body1')
                with ui.row().classes('w-full justify-end'):
                    ui.button('Cancel', on_click=dialog.close).props('flat')
                    ui.button('RESET', on_click=lambda: _do_reset(port, dialog)).props('flat color=negative')
            dialog.open()

        async def _do_reset(port, dialog):
            if not _is_authorized():
                dialog.close()
                open_unlock_dialog()
                return
            success = await modbus_client.reset_accumulated_flow(port)
            if success:
                ui.notify("Total flow reset successful")
            else:
                ui.notify("Reset failed - check connection", type='negative')
            dialog.close()

        @ui.refreshable
        def render_sensor_data():
            elements.clear()
            temp_unit, pres_unit, flow_unit = get_effective_units(port_num)
            volume_unit = volume_unit_for_flow_unit(flow_unit)
            
            def open_settings(metric, label):
                if not _is_authorized():
                    open_unlock_dialog()
                    return
                GaugeSettingsDialog(port_num, metric, label, on_save=update_single_card).open()

            if "MP-F" in sensor_type:
                # Main Grid (Top & Middle Rows) - Increase vertical padding
                with ui.row().classes('w-full justify-between items-start q-py-xl q-px-md no-wrap border-b border-gray-800'):
                    
                    # Left Column: Temp over Pressure - Increase gap
                    with ui.column().classes('items-center gap-24'):
                        with ui.column().classes('items-center cursor-pointer').on('click', lambda: open_settings('temp', f'Temperature ({temp_unit})')):
                            ui.label(f"Temp ({temp_unit})").classes('text-subtitle2 text-grey')
                            elements['temp_knob'] = ui.knob(0, min=-50, max=200, show_value=True).props('size="105px" track-color="dark" readonly color="gauge-color"')
                        
                        with ui.column().classes('items-center cursor-pointer').on('click', lambda: open_settings('pres', f'Pressure ({pres_unit})')):
                            ui.label(f"Pressure ({pres_unit})").classes('text-subtitle2 text-grey')
                            elements['pres_knob'] = ui.knob(0, min=0, max=200, show_value=True).props('size="105px" track-color="dark" readonly color="gauge-color"')

                    # Center Column: Image over Valve
                    with ui.column().classes('items-center justify-between self-stretch py-2'):
                        if img_src:
                            rel_src = f"/iodd_assets/{os.path.relpath(img_src, os.path.abspath(IODD_DIR))}"
                            ui.image(rel_src).classes('w-48 h-48 object-cover aspect-square bg-white rounded-lg shadow-md border border-gray-700').props('fit="contain"')
                        
                        with ui.column().classes('items-center mt-12'): # Added specific margin top
                            ui.label("VALVE").classes('text-subtitle2 text-grey-5 font-bold')
                            elements['valve_toggle'] = ValveToggle(
                                port_num,
                                initial_state=False,
                                client=modbus_client,
                                can_control_fn=_is_authorized,
                                on_unauthorized=open_unlock_dialog,
                            ).classes('scale-90')

                    # Right Column: Humidity over Flow Rate - Increase gap
                    with ui.column().classes('items-center gap-24'):
                        with ui.column().classes('items-center cursor-pointer').on('click', lambda: open_settings('hum', 'Humidity (%)')):
                            ui.label(f"Humidity (%)").classes('text-subtitle2 text-grey')
                            elements['hum_knob'] = ui.knob(0, min=0, max=100, show_value=True).props('size="105px" track-color="dark" readonly color="gauge-color"')

                        with ui.column().classes('items-center cursor-pointer').on('click', lambda: open_settings('flow', f'Flow Rate ({flow_unit})')):
                            ui.label(f"Flow Rate ({flow_unit})").classes('text-subtitle2 text-grey')
                            elements['flow_knob'] = ui.knob(0, min=0, max=200, show_value=True).props('size="105px" track-color="dark" readonly color="gauge-color"')

                # Bottom Row: Total Flow & Reset Button
                with ui.row().classes('w-full justify-center items-center q-pa-sm bg-black/20 rounded-b gap-8'):
                    with ui.row().classes('items-center gap-3'):
                        ui.label("TOTAL FL:").classes('text-subtitle1 text-grey-5 font-bold')
                        elements['flow_tot_lbl'] = ui.label(f"0 {volume_unit}").classes('text-h6 text-white text-bold')
                    
                    ui.button("RESET", on_click=lambda: reset_flow(port_num)).classes('w-[168px] h-[72px] rounded-full border-4 border-solid border-white text-white font-bold text-lg tracking-wider shadow-sm shrink-0 scale-90').style('background-color: #303030 !important').props('unelevated no-caps')

            elif "GP-M" in sensor_type:
                # GP-M Layout: Image center, Knobs left/right
                with ui.row().classes('w-full justify-around items-center q-pa-lg'):
                    with ui.column().classes('items-center cursor-pointer').on('click', lambda: open_settings('pres', f'Pressure ({pres_unit})')):
                        ui.label(f"Pressure ({pres_unit})").classes('text-h6 text-grey')
                        elements['pres_knob'] = ui.knob(0, min=-50, max=200, show_value=True).props('size="160px" track-color="dark" readonly color="gauge-color"')
                    
                    if img_src:
                        rel_src = f"/iodd_assets/{os.path.relpath(img_src, os.path.abspath(IODD_DIR))}"
                        ui.image(rel_src).classes('w-48 h-48 object-cover aspect-square bg-white rounded-lg shadow-md border border-gray-700').props('fit="contain"')

                    with ui.column().classes('items-center cursor-pointer').on('click', lambda: open_settings('temp', f'Temperature ({temp_unit})')):
                        ui.label(f"Temp ({temp_unit})").classes('text-h6 text-grey')
                        elements['temp_knob'] = ui.knob(0, min=-50, max=200, show_value=True).props('size="160px" track-color="dark" readonly color="gauge-color"')
            else:
                elements['generic'] = ui.label("Generic Sensor Data").classes('text-h6 text-grey q-pa-xl')
                
        with data_card:
            render_sensor_data()
            
        def update_single_card():
            data = modbus_client.port_data.get(port_num, {})
            port_online = modbus_client.port_status.get(port_num, False)
            
            is_simulating = settings.get("use_simulation", False)
            if is_simulating:
                import random
                if "MP-F" in sensor_type:
                    data = {
                        '1FlowInst': random.uniform(10, 500) * 10,
                        '1FlowTotal': simulate_raw_flow_total(random.uniform(100, 5000)),
                        '1Pressure': random.uniform(50, 800),
                        '1Temperature': random.uniform(200, 800),
                        '1Humidity': random.uniform(300, 700)
                    }
                elif "GP-M" in sensor_type:
                    data = {
                        'Pressure': random.uniform(0, 5000),
                        'Temp': random.uniform(200, 800)
                    }

            new_icon_src = '/iodd_assets/assets/connected.png' if port_online else '/iodd_assets/assets/disconnected.png'
            if sensor_status_icon.source != new_icon_src:
                sensor_status_icon.set_source(new_icon_src)

            new_status_txt = 'Sensor Connected' if port_online else ('Sensor Disconnected (Simulating)' if is_simulating else 'Sensor Disconnected')
            if sensor_status_lbl.text != new_status_txt:
                sensor_status_lbl.set_text(new_status_txt)
                if port_online:
                    sensor_status_lbl.classes(replace='text-grey', add='text-green')
                else:
                    sensor_status_lbl.classes(replace='text-green', add='text-grey')
                
            if not data and not port_online and not is_simulating:
                return
            
            temp_unit, pres_unit, flow_unit = get_effective_units(port_num)
            volume_unit = volume_unit_for_flow_unit(flow_unit)
            
            def _get_sensor_val(key, v_type):
                # Try to find value by key (either simplified ID or descriptive label)
                raw_val = data.get(key)
                if raw_val is None:
                    # Fallback: check if we have it under a descriptive name from IODD
                    smap = sensor_parser.get_sensor_map(sensor_type)
                    for k, v in smap.items():
                        if v.get('display_name') and key in v['display_name']:
                             raw_val = data.get(k)
                             break
                
                if raw_val is None: return 0.0

                # Keyence sensors use a 0.1 resolution multiplier for base engineering units
                # Divide by 10.0 BEFORE unit conversion so affine conversions (°C <-> °F) are exact
                return apply_unit_scaling(raw_val / 10.0, v_type, port_num)

            def update_knob(el_key, val, metric_name, default_max, default_caut, default_warn, default_color_norm, default_color_caut, default_color_warn):
                knob = elements.get(el_key)
                if not knob: return
                
                max_val = float(settings.get(f"{port_num}_{metric_name}_max", default_max))
                caut_val = float(settings.get(f"{port_num}_{metric_name}_caution", default_caut))
                warn_val = float(settings.get(f"{port_num}_{metric_name}_warn", default_warn))
                
                color_norm = settings.get(f"{port_num}_{metric_name}_color_norm", default_color_norm)
                color_caut = settings.get(f"{port_num}_{metric_name}_color_caut", default_color_caut)
                color_warn = settings.get(f"{port_num}_{metric_name}_color_warn", default_color_warn)
                
                r_val = round(val, 1)
                if val >= warn_val:
                    color = color_warn
                elif val >= caut_val:
                    color = color_caut
                else:
                    color = color_norm
                    
                curr_state = (r_val, max_val, color)
                if getattr(knob, '_last_state', None) != curr_state:
                    knob._last_state = curr_state
                    knob.value = r_val
                    knob.props(f'max={max_val}')
                    knob.style(f'--gauge-color: {color} !important; color: {color} !important')
                    knob.update()

            if "MP-F" in sensor_type:
                flow = _get_sensor_val('1FlowInst', 'flow')
                reso_factor = modbus_client.get_accum_flow_resolution(port_num)
                flow_tot_native = apply_accum_resolution(data.get('1FlowTotal', 0), reso_factor)
                flow_tot = apply_unit_scaling(flow_tot_native, 'flow_total', port_num)
                pressure = _get_sensor_val('1Pressure', 'pres')
                temp = _get_sensor_val('1Temperature', 'temp')
                hum = _get_sensor_val('1Humidity', 'hum')

                # Enforce Defaults: Temp 200, Pres 200, Hum 100, Flow 200
                update_knob('temp_knob', temp, 'temp', 200, 160, 180, "#ef4444", "#f59e0b", "#991b1b")
                update_knob('pres_knob', pressure, 'pres', 200, 160, 180, "#f59e0b", "#fbbf24", "#ef4444")
                update_knob('hum_knob', hum, 'hum', 100, 80, 90, "#3b82f6", "#60a5fa", "#2563eb")
                update_knob('flow_knob', flow, 'flow', 200, 160, 180, "#3b82f6", "#60a5fa", "#2563eb")

                if tot_lbl := elements.get('flow_tot_lbl'):
                    new_tot_text = format_total_flow(flow_tot, volume_unit, reso_factor)
                    if tot_lbl.text != new_tot_text:
                        tot_lbl.set_text(new_tot_text)
                
                v_raw = _get_sensor_val('1ValveState', 'boolean')
                if toggle := elements.get('valve_toggle'):
                    toggle.update_state(bool(int(v_raw * 10.0)))

            elif "GP-M" in sensor_type:
                pressure = _get_sensor_val('Pressure', 'pres')
                temp = _get_sensor_val('Temp', 'temp')

                update_knob('pres_knob', pressure, 'pres', 200, 160, 180, "#f59e0b", "#fbbf24", "#ef4444")
                update_knob('temp_knob', temp, 'temp', 200, 160, 180, "#ef4444", "#f59e0b", "#991b1b")
            else:
                gen_lbl = elements.get('generic')
                if gen_lbl:
                    new_gen_text = ", ".join([f"{k}: {v}" for k, v in data.items()])
                    if gen_lbl.text != new_gen_text:
                        gen_lbl.set_text(new_gen_text)

        ui.timer(1.0, update_single_card)
        
        # Override Settings Card (only shown when local kiosk or authenticated operator)
        if _is_authorized():
            with ui.card().classes('dashboard-card w-full max-w-3xl q-mt-lg'):
                ui.label("Unit Selection & Scaling").classes('text-h6 text-primary q-mb-md')
                
                override_cb = ui.checkbox("Override Global Units").bind_value(settings, f"{port_num}_override_units")
                override_cb.on('update:model-value', lambda: [save_settings(), render_sensor_data.refresh()])
                
                with ui.row().classes('items-center gap-6 q-mt-sm q-ml-md').bind_visibility_from(override_cb, 'value'):
                    temp_u = ui.select(['°C', '°F'], label="Display Temp Unit").classes('w-32')
                    temp_u.bind_value(settings, f"{port_num}_temp_unit")
                    temp_u.on('update:model-value', lambda: [save_settings(), render_sensor_data.refresh()])
                    
                    pres_u = ui.select(['kPa', 'MPa', 'psi', 'bar'], label="Display Pres Unit").classes('w-32')
                    pres_u.bind_value(settings, f"{port_num}_pres_unit")
                    pres_u.on('update:model-value', lambda: [save_settings(), render_sensor_data.refresh()])
                    
                    flow_u = ui.select(['L/min', 'CFM'], label="Display Flow Unit").classes('w-32')
                    flow_u.bind_value(settings, f"{port_num}_flow_unit")
                    flow_u.on('update:model-value', lambda: [save_settings(), render_sensor_data.refresh()])

                ui.separator().classes('q-my-md')
                
                rescale_cb = ui.checkbox("Rescale Output (Apply Math Conversion)").bind_value(settings, f"{port_num}_rescale")
                rescale_cb.on('update:model-value', lambda: [save_settings(), render_sensor_data.refresh()])
                
                with ui.row().classes('items-center gap-6 q-mt-sm q-ml-md').bind_visibility_from(rescale_cb, 'value'):
                    scale_temp_f = ui.select(['°C', '°F'], label="Scale TEMP From").classes('w-40')
                    scale_temp_f.bind_value(settings, f"{port_num}_scale_from_temp")
                    scale_temp_f.on('update:model-value', lambda: [save_settings(), render_sensor_data.refresh()])
                    
                    scale_pres_f = ui.select(['kPa', 'MPa', 'psi', 'bar'], label="Scale PRES From").classes('w-40')
                    scale_pres_f.bind_value(settings, f"{port_num}_scale_from_pres")
                    scale_pres_f.on('update:model-value', lambda: [save_settings(), render_sensor_data.refresh()])

                    scale_flow_f = ui.select(['L/min', 'CFM'], label="Scale FLOW From").classes('w-40')
                    scale_flow_f.bind_value(settings, f"{port_num}_scale_from_flow")
                    scale_flow_f.on('update:model-value', lambda: [save_settings(), render_sensor_data.refresh()])
                    
                    scale_flow_t_f = ui.select(['L', 'ft³', 'gal'], label="Scale TOTAL FLOW From").classes('w-40')
                    scale_flow_t_f.bind_value(settings, f"{port_num}_scale_from_flow_total")
                    scale_flow_t_f.on('update:model-value', lambda: [save_settings(), render_sensor_data.refresh()])
