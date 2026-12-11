import os
from nicegui import ui
from shared_state import settings, modbus_client, opcua_client, sensor_parser, get_effective_units, apply_unit_scaling, get_configured_masters

@ui.page('/')
def index():
    with ui.header().classes('bg-dark text-white items-center q-pa-md shadow-2'):
        ui.label('Compressor Room Dashboard').classes('text-h5 font-bold tracking-wide')
        ui.space()
        with ui.row().classes('items-center gap-4'):
            with ui.row().classes('items-center gap-2'):
                global_status = ui.image('/iodd_assets/assets/disconnected.png').classes('w-6 h-6 object-contain')
                master_status_lbl = ui.label('I-O Link Master').classes('text-subtitle1 text-grey')
        ui.space()
        ui.button('Charts', icon='show_chart', on_click=lambda: ui.navigate.to('/charts')).props('flat')
        ui.button('Configuration', icon='settings', on_click=lambda: ui.navigate.to('/config')).props('flat')

    gp_pic = "/iodd_assets/extracted_KEYENCE_GP-MT_IO-Link_V1_0/KEYENCE_GP-MT_IO-Link_V1_0/KEYENCE-GP-MT-pic.png"
    mp_pic = "/iodd_assets/extracted_mp_f/KEYENCE_MP-F_IO-Link_V1_0/KEYENCE-MP-F80-pic.png"

    gp_ports = [p for p, t in settings.items() if p.isdigit() and "GP-M" in t]
    mp_ports = [p for p, t in settings.items() if p.isdigit() and "MP-F" in t]
    
    # Fallback to sensible defaults if unconfigured
    # Map detected sensors to slots while ensuring absolute uniqueness across all slots
    used_ports = set()
    
    # First, reserve all manually assigned ports
    manual_slots = ["slot_gp1", "slot_gp2", "slot_mp1", "slot_mp2", "slot_mp3"]
    for s_key in manual_slots:
        val = settings.get(s_key, "Auto")
        if val != "Auto":
            used_ports.add(str(val))

    def assign_unique(slot_key, ports_list, index, default_p):
        # 1. Check for manual override
        manual_val = settings.get(slot_key, "Auto")
        if manual_val != "Auto":
            return str(manual_val)
            
        # 2. Try auto-detection if not overridden
        port = ports_list[index] if len(ports_list) > index else default_p
        
        # If this port is already assigned (manually or previously auto-assigned), 
        # pick the next available numeric ID
        p_val = int(port) if port.isdigit() else 1
        while str(port) in used_ports:
            p_val += 1
            port = str(p_val)
            
        used_ports.add(str(port))
        return str(port)

    # Assign roles based on common layout: GP for tanks, MP for outlets
    gp1 = assign_unique("slot_gp1", gp_ports, 0, "2")
    gp2 = assign_unique("slot_gp2", gp_ports, 1, "3")
    mp1 = assign_unique("slot_mp1", mp_ports, 0, "1")
    mp2 = assign_unique("slot_mp2", mp_ports, 1, "4")
    mp3 = assign_unique("slot_mp3", mp_ports, 2, "5")

    ui_elements = {}

    # Custom CSS to manage visibility breakpoints because Tailwind's hidden md:block 
    # clashes with nested absolute positioning in NiceGUI under certain conditions.
    ui.add_head_html('''
        <style>
            .desktop-view { display: none !important; }
            .mobile-view { display: flex !important; }
            @media (min-width: 768px) {
                .desktop-view { display: block !important; }
                .mobile-view { display: none !important; }
            }
            .red-x-container {
                position: absolute;
                top: 0;
                left: 0;
                width: 100%;
                height: 100%;
                pointer-events: none;
                z-index: 30;
                display: flex;
                align-items: center;
                justify-content: center;
            }
        </style>
    ''')

    with ui.element('div').classes('w-full flex justify-center items-center q-pa-md'):
        
        # --- DESKTOP VIEW (Hidden on Mobile) ---
        # Container
        with ui.element('div').classes('desktop-view relative w-full max-w-[1400px] shadow-2xl rounded-xl overflow-hidden bg-black/50 border border-gray-800'):
            # Background
            ui.image('/iodd_assets/assets/compressor_dashboard.png?v=2').classes('w-full h-auto block opacity-90')
            
            # Interactive Zones
            # 1. Compressor (GA 15 VSDs)
            ui.element('div').classes('absolute compressor-zone z-10').style('top: 19%; left: 3%; width: 22.5%; height: 74%;').on('click', lambda: ui.navigate.to('/compressor'))
            
            # Compressor Status Tooltip (centered cleanly above the GA 15 VSDs cabinet)
            with ui.element('div').classes('absolute z-20').style('top: 11%; left: 14.3%; transform: translate(-50%, -50%);'):
                with ui.element('div').classes('flex items-center gap-2 live-badge whitespace-nowrap'):
                    ui.icon('power', color='green').classes('text-xl')
                    ui_elements['comp_status'] = ui.label('Ready')

            # 2. GP-M010T #1 (Wet Tank Out -> FX 61N Dryer)
            with ui.element('div').classes('absolute z-20').style('top: 29%; left: 50%; transform: translate(-50%, -50%);'):
                with ui.element('div').classes('flex flex-col items-center interactive-element cursor-pointer').on('click', lambda: ui.navigate.to(f'/sensor/{gp1}')):
                    ui.label(settings.get(f"{gp1}_name") or 'Wet Air').classes('text-white text-sm font-bold select-none drop-shadow-md q-mb-xs whitespace-nowrap')
                    with ui.element('div').classes('relative'):
                        ui.image(gp_pic).classes('w-16 h-auto filter opacity-50 rounded-xl bg-white/10 p-1.5 drop-shadow hover:brightness-125 hover:opacity-100 transition-all')
                        with ui.element('div').classes('red-x-container') as x:
                            ui_elements['gp1_x'] = x
                            ui.html('<svg width="100%" height="100%" viewBox="0 0 100 100" preserveAspectRatio="none"><line x1="10" y1="10" x2="90" y2="90" stroke="red" stroke-width="4"/><line x1="90" y1="10" x2="10" y2="90" stroke="red" stroke-width="4"/></svg>')
                    with ui.row().classes('live-badge q-mt-xs whitespace-nowrap'):
                        ui_elements['gp1_val'] = ui.label('---')
            
            # 3. GP-M010T #2 (FX 61N Dryer Out -> Dry Tank)
            with ui.element('div').classes('absolute z-20').style('top: 76%; left: 67.5%; transform: translate(-50%, -50%);'):
                with ui.element('div').classes('flex flex-col items-center interactive-element cursor-pointer').on('click', lambda: ui.navigate.to(f'/sensor/{gp2}')):
                    ui.label(settings.get(f"{gp2}_name") or 'Dry Air').classes('text-white text-sm font-bold select-none drop-shadow-md q-mb-xs whitespace-nowrap')
                    with ui.element('div').classes('relative'):
                        ui.image(gp_pic).classes('w-16 h-auto filter opacity-50 rounded-xl bg-white/10 p-1.5 drop-shadow hover:brightness-125 hover:opacity-100 transition-all')
                        with ui.element('div').classes('red-x-container') as x:
                            ui_elements['gp2_x'] = x
                            ui.html('<svg width="100%" height="100%" viewBox="0 0 100 100" preserveAspectRatio="none"><line x1="10" y1="10" x2="90" y2="90" stroke="red" stroke-width="4"/><line x1="90" y1="10" x2="10" y2="90" stroke="red" stroke-width="4"/></svg>')
                    with ui.row().classes('live-badge q-mt-xs whitespace-nowrap'):
                        ui_elements['gp2_val'] = ui.label('---')

            # 4. MP-FN80 #1 (Outlet 1 - Top Dry Tank Pipe)
            with ui.element('div').classes('absolute z-20').style('top: 19.8%; left: 91.4%; transform: translate(-50%, -50%);'):
                with ui.element('div').classes('flex flex-col items-center interactive-element cursor-pointer').on('click', lambda: ui.navigate.to(f'/sensor/{mp1}')):
                    ui.label(settings.get(f"{mp1}_name") or 'Outlet 1').classes('text-white text-sm font-bold select-none drop-shadow-md q-mb-xs whitespace-nowrap')
                    with ui.element('div').classes('relative'):
                        ui.image(mp_pic).classes('w-14 h-auto filter opacity-50 rounded-xl bg-white/10 p-1.5 drop-shadow hover:brightness-125 hover:opacity-100 transition-all')
                        with ui.element('div').classes('red-x-container') as x:
                            ui_elements['mp1_x'] = x
                            ui.html('<svg width="100%" height="100%" viewBox="0 0 100 100" preserveAspectRatio="none"><line x1="10" y1="10" x2="90" y2="90" stroke="red" stroke-width="4"/><line x1="90" y1="10" x2="10" y2="90" stroke="red" stroke-width="4"/></svg>')
                    with ui.column().classes('live-badge q-mt-xs items-center gap-0 leading-tight whitespace-nowrap'):
                        ui_elements['mp1_flow'] = ui.label('---')
                        ui_elements['mp1_pres'] = ui.label('---')

            # 5. MP-FN80 #2 (Outlet 2 - Middle Dry Tank Pipe)
            with ui.element('div').classes('absolute z-20').style('top: 49.8%; left: 91.4%; transform: translate(-50%, -50%);'):
                with ui.element('div').classes('flex flex-col items-center interactive-element cursor-pointer').on('click', lambda: ui.navigate.to(f'/sensor/{mp2}')):
                    ui.label(settings.get(f"{mp2}_name") or 'Outlet 2').classes('text-white text-sm font-bold select-none drop-shadow-md q-mb-xs whitespace-nowrap')
                    with ui.element('div').classes('relative'):
                        ui.image(mp_pic).classes('w-14 h-auto filter opacity-50 rounded-xl bg-white/10 p-1.5 drop-shadow hover:brightness-125 hover:opacity-100 transition-all')
                        with ui.element('div').classes('red-x-container') as x:
                            ui_elements['mp2_x'] = x
                            ui.html('<svg width="100%" height="100%" viewBox="0 0 100 100" preserveAspectRatio="none"><line x1="10" y1="10" x2="90" y2="90" stroke="red" stroke-width="4"/><line x1="90" y1="10" x2="10" y2="90" stroke="red" stroke-width="4"/></svg>')
                    with ui.column().classes('live-badge q-mt-xs items-center gap-0 leading-tight whitespace-nowrap'):
                        ui_elements['mp2_flow'] = ui.label('---')
                        ui_elements['mp2_pres'] = ui.label('---')

            # 6. MP-FN80 #3 (Outlet 3 - Bottom Dry Tank Pipe)
            with ui.element('div').classes('absolute z-20').style('top: 79.8%; left: 91.4%; transform: translate(-50%, -50%);'):
                with ui.element('div').classes('flex flex-col items-center interactive-element cursor-pointer').on('click', lambda: ui.navigate.to(f'/sensor/{mp3}')):
                    ui.label(settings.get(f"{mp3}_name") or 'Outlet 3').classes('text-white text-sm font-bold select-none drop-shadow-md q-mb-xs whitespace-nowrap')
                    with ui.element('div').classes('relative'):
                        ui.image(mp_pic).classes('w-14 h-auto filter opacity-50 rounded-xl bg-white/10 p-1.5 drop-shadow hover:brightness-125 hover:opacity-100 transition-all')
                        with ui.element('div').classes('red-x-container') as x:
                            ui_elements['mp3_x'] = x
                            ui.html('<svg width="100%" height="100%" viewBox="0 0 100 100" preserveAspectRatio="none"><line x1="10" y1="10" x2="90" y2="90" stroke="red" stroke-width="4"/><line x1="90" y1="10" x2="10" y2="90" stroke="red" stroke-width="4"/></svg>')
                    with ui.column().classes('live-badge q-mt-xs items-center gap-0 leading-tight whitespace-nowrap'):
                        ui_elements['mp3_flow'] = ui.label('---')
                        ui_elements['mp3_pres'] = ui.label('---')
        
        # --- MOBILE VIEW (Hidden on Desktop) ---
        with ui.column().classes('mobile-view w-full gap-4'):
            
            # Compressor Card
            with ui.card().classes('w-full bg-dark bg-opacity-80 p-4 border border-gray-700 cursor-pointer').on('click', lambda: ui.navigate.to('/compressor')):
                with ui.row().classes('items-center gap-4'):
                    ui.icon('power', color='green').classes('text-4xl')
                    with ui.column().classes('gap-0'):
                        ui.label('Atlas Copco VSDS').classes('text-lg font-bold')
                        ui_elements['comp_status_mob'] = ui.label('Ready').classes('text-grey')

            # GP-M Cards
            for p, name_fallback, key_prefix in [(gp1, 'Wet Air', 'gp1'), (gp2, 'Dry Air', 'gp2')]:
                # We need a proper closure for the loop variables to avoid lambda bleeding
                def _make_gp_card(port, fb_name, ui_key):
                    name = settings.get(f"{port}_name") or fb_name
                    with ui.card().classes('w-full bg-dark bg-opacity-80 p-4 border border-gray-700 cursor-pointer').on('click', lambda: ui.navigate.to(f'/sensor/{port}')):
                        with ui.row().classes('items-center justify-between w-full'):
                            with ui.row().classes('items-center gap-4'):
                                with ui.element('div').classes('relative w-12 h-12'):
                                    ui.image(gp_pic).classes('w-full h-full object-contain filter opacity-80')
                                    with ui.element('div').classes('red-x-container') as x:
                                        ui_elements[f'{ui_key}_x_mob'] = x
                                        ui.html('<svg width="100%" height="100%" viewBox="0 0 100 100" preserveAspectRatio="none"><line x1="10" y1="10" x2="90" y2="90" stroke="red" stroke-width="4"/><line x1="90" y1="10" x2="10" y2="90" stroke="red" stroke-width="4"/></svg>')
                                ui.label(name).classes('text-lg font-bold')
                            ui_elements[f'{ui_key}_val_mob'] = ui.label('---').classes('text-xl text-primary font-bold')
                _make_gp_card(p, name_fallback, key_prefix)
                
            # MP-F Cards
            for p, name_fallback, key_prefix in [(mp1, 'Outlet 1', 'mp1'), (mp2, 'Outlet 2', 'mp2'), (mp3, 'Outlet 3', 'mp3')]:
                def _make_mp_card(port, fb_name, ui_key):
                    name = settings.get(f"{port}_name") or fb_name
                    with ui.card().classes('w-full bg-dark bg-opacity-80 p-4 border border-gray-700 cursor-pointer').on('click', lambda: ui.navigate.to(f'/sensor/{port}')):
                        with ui.row().classes('items-center justify-between w-full'):
                            with ui.row().classes('items-center gap-4'):
                                with ui.element('div').classes('relative w-12 h-12'):
                                    ui.image(mp_pic).classes('w-12 h-12 object-contain filter opacity-80')
                                    with ui.element('div').classes('red-x-container') as x:
                                        ui_elements[f'{ui_key}_x_mob'] = x
                                        ui.html('<svg width="100%" height="100%" viewBox="0 0 100 100" preserveAspectRatio="none"><line x1="10" y1="10" x2="90" y2="90" stroke="red" stroke-width="4"/><line x1="90" y1="10" x2="10" y2="90" stroke="red" stroke-width="4"/></svg>')
                                ui.label(name).classes('text-lg font-bold')
                            with ui.column().classes('gap-0 items-end'):
                                ui_elements[f'{ui_key}_flow_mob'] = ui.label('---').classes('text-lg text-primary font-bold')
                                ui_elements[f'{ui_key}_pres_mob'] = ui.label('---').classes('text-sm text-secondary')
                _make_mp_card(p, name_fallback, key_prefix)
                    
    def update_cards():
        masters = get_configured_masters()
        is_sim = settings.get("use_simulation", False)
        if len(masters) > 1:
            online_cnt = len(masters) if is_sim else sum(1 for m in masters if modbus_client.master_status.get(m["ip"], False))
            all_online = (online_cnt == len(masters))
            new_status_src = '/iodd_assets/assets/connected.png' if all_online else '/iodd_assets/assets/disconnected.png'
            new_master_lbl = f"IO-Link Masters ({online_cnt}/{len(masters)})"
        else:
            new_status_src = '/iodd_assets/assets/connected.png' if (modbus_client.master_online or is_sim) else '/iodd_assets/assets/disconnected.png'
            new_master_lbl = 'I-O Link Master'

        if global_status.source != new_status_src:
            global_status.set_source(new_status_src)
        if master_status_lbl.text != new_master_lbl:
            master_status_lbl.set_text(new_master_lbl)
            
        def _set_label(key, text):
            el = ui_elements.get(key)
            if el and el.text != text:
                el.set_text(text)

        def _set_vis(key, is_visible):
            el = ui_elements.get(key)
            if el and el.visible != is_visible:
                el.set_visibility(is_visible)

        # Update Compressor status
        if opcua_client and opcua_client.connected:
            comp_state = "RUNNING" if opcua_client.data.get("running") else "STOPPED"
            comp_lbl = f"{comp_state} | {opcua_client.data.get('pressure', 0):.1f} kPa"
            _set_label('comp_status', comp_lbl)
            _set_label('comp_status_mob', comp_lbl)
        else:
            _set_label('comp_status', "OFFLINE")
            _set_label('comp_status_mob', "OFFLINE")
            
        def _get_val(p, key, unit, v_type):
            is_simulating = settings.get("use_simulation", False)
            data = {}
            if is_simulating:
                import random
                s_type = settings.get(str(p), "")
                if "MP-F" in s_type:
                    data = {
                        '1FlowInst': random.uniform(10, 500) * 10,
                        '1Pressure': random.uniform(50, 800)
                    }
                elif "GP-M" in s_type:
                    data = {
                        'Pressure': random.uniform(0, 5000),
                        'Temp': random.uniform(200, 800)
                    }
            else:
                data = modbus_client.port_data.get(int(p), {})
            
            if not data: return '---'

            # Try to find value by key (either simplified ID or descriptive label)
            raw_val = data.get(key)
            if raw_val is None:
                # Fallback: check if we have it under a descriptive name from IODD
                pid = settings.get(str(p))
                if pid:
                    smap = sensor_parser.get_sensor_map(pid)
                    for k, v in smap.items():
                        if v.get('display_name') and key in v['display_name']:
                             raw_val = data.get(k)
                             break
            
            if raw_val is None: return '---'

            # Keyence sensors use a 0.1 resolution multiplier for base engineering units
            # Divide by 10.0 BEFORE unit conversion so affine conversions (°C <-> °F) are exact
            val = apply_unit_scaling(raw_val / 10.0, v_type, int(p))
            
            return f"{val:.1f} {unit}"

        # Get units
        t_gp1, p_gp1, _ = get_effective_units(int(gp1))
        t_gp2, p_gp2, _ = get_effective_units(int(gp2))
        _, p_mp1, f_mp1 = get_effective_units(int(mp1))
        _, p_mp2, f_mp2 = get_effective_units(int(mp2))
        _, p_mp3, f_mp3 = get_effective_units(int(mp3))

        # Compute each sensor reading once and mirror to both desktop & mobile elements
        v_gp1 = _get_val(gp1, 'Pressure', p_gp1, 'pres')
        _set_label('gp1_val', v_gp1)
        _set_label('gp1_val_mob', v_gp1)
        
        v_gp2 = _get_val(gp2, 'Pressure', p_gp2, 'pres')
        _set_label('gp2_val', v_gp2)
        _set_label('gp2_val_mob', v_gp2)
        
        f_m1 = _get_val(mp1, '1FlowInst', f_mp1, 'flow')
        p_m1 = _get_val(mp1, '1Pressure', p_mp1, 'pres')
        _set_label('mp1_flow', f_m1)
        _set_label('mp1_pres', p_m1)
        _set_label('mp1_flow_mob', f_m1)
        _set_label('mp1_pres_mob', p_m1)
        
        f_m2 = _get_val(mp2, '1FlowInst', f_mp2, 'flow')
        p_m2 = _get_val(mp2, '1Pressure', p_mp2, 'pres')
        _set_label('mp2_flow', f_m2)
        _set_label('mp2_pres', p_m2)
        _set_label('mp2_flow_mob', f_m2)
        _set_label('mp2_pres_mob', p_m2)
        
        f_m3 = _get_val(mp3, '1FlowInst', f_mp3, 'flow')
        p_m3 = _get_val(mp3, '1Pressure', p_mp3, 'pres')
        _set_label('mp3_flow', f_m3)
        _set_label('mp3_pres', p_m3)
        _set_label('mp3_flow_mob', f_m3)
        _set_label('mp3_pres_mob', p_m3)

        # Update Red X overlays based on actual port status
        is_sim = settings.get("use_simulation", False)
        for p, key in [(gp1, 'gp1'), (gp2, 'gp2'), (mp1, 'mp1'), (mp2, 'mp2'), (mp3, 'mp3')]:
            status = modbus_client.port_status.get(int(p), False) if not is_sim else True
            _set_vis(f'{key}_x', not status)
            _set_vis(f'{key}_x_mob', not status)

    ui.timer(1.0, update_cards)
