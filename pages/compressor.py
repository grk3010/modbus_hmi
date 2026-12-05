import time
from nicegui import ui, app
from shared_state import (
    opcua_client,
    can_control_hardware,
    get_client_ip,
    check_login_rate_limit,
    verify_config_password,
    record_login_failure,
    clear_login_failures,
)
from components import KeyboardInput


@ui.page('/compressor')
def compressor_page():
    client = ui.context.client

    with ui.header().classes('bg-dark text-white items-center q-pa-md shadow-2'):
        ui.button(icon='arrow_back', on_click=lambda: ui.navigate.to('/')).props('flat')
        ui.label('Compressor Control (OPC-UA)').classes('text-h5 font-bold')
        ui.space()
        with ui.row().classes('items-center gap-2'):
            status_icon = ui.image('/iodd_assets/assets/disconnected.png').classes('w-6 h-6 object-contain')
            status_lbl = ui.label('OPC-UA Disconnected').classes('text-subtitle1 text-grey')

    def open_unlock_dialog():
        with ui.dialog() as dlg, ui.card().classes('w-80 bg-[#1a1c1e] text-white border-2 border-primary'):
            dlg.on('hide', dlg.delete)
            ui.label('Operator Authentication').classes('text-h6 font-bold text-primary')
            ui.label('Sign in to enable remote compressor controls.').classes('text-xs text-grey-4')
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
                    ui.navigate.to('/compressor')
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

    with ui.column().classes('w-full items-center q-pa-md'):
        if not can_control_hardware(client):
            with ui.row().classes('w-full max-w-3xl items-center justify-between bg-amber-900/40 text-amber-200 px-4 py-2 rounded border border-amber-700 q-mb-md'):
                with ui.row().classes('items-center gap-2'):
                    ui.icon('lock', size='sm')
                    ui.label('Remote Read-Only Mode — Sign in to start or stop compressor.').classes('text-sm')
                ui.button('Unlock', icon='lock_open', on_click=open_unlock_dialog).props('dense color=amber text-color=black')

        with ui.card().classes('dashboard-card w-full max-w-3xl items-center gap-6'):
            state_badge = ui.label('OFFLINE').classes('text-h4 font-bold text-grey-5 tracking-wider')

            with ui.row().classes('w-full justify-around items-center gap-6 q-my-md'):
                with ui.column().classes('items-center'):
                    ui.label('Discharge Pressure').classes('text-subtitle2 text-grey')
                    pres_lbl = ui.label('--- kPa').classes('text-h5 font-bold text-amber-400')
                with ui.column().classes('items-center'):
                    ui.label('Temperature').classes('text-subtitle2 text-grey')
                    temp_lbl = ui.label('--- °C').classes('text-h5 font-bold text-red-400')
                with ui.column().classes('items-center'):
                    ui.label('Running Hours').classes('text-subtitle2 text-grey')
                    hrs_lbl = ui.label('--- h').classes('text-h5 font-bold text-cyan-400')

            async def handle_start():
                if not can_control_hardware(client):
                    open_unlock_dialog()
                    return
                ok = await opcua_client.start_compressor()
                ui.notify('Start command sent.' if ok else 'Start failed — check OPC-UA connection.', type='positive' if ok else 'negative')

            async def handle_stop():
                if not can_control_hardware(client):
                    open_unlock_dialog()
                    return
                ok = await opcua_client.stop_compressor()
                ui.notify('Stop command sent.' if ok else 'Stop failed — check OPC-UA connection.', type='positive' if ok else 'negative')

            with ui.row().classes('w-full justify-center gap-6 q-mt-md'):
                ui.button('START', icon='play_arrow', on_click=handle_start).props('color=positive').classes('w-40 h-16 text-lg')
                ui.button('STOP', icon='stop', on_click=handle_stop).props('color=negative').classes('w-40 h-16 text-lg')

    def update_compressor():
        connected = bool(opcua_client and opcua_client.connected)
        new_src = '/iodd_assets/assets/connected.png' if connected else '/iodd_assets/assets/disconnected.png'
        if status_icon.source != new_src:
            status_icon.set_source(new_src)

        new_status = 'OPC-UA Connected' if connected else 'OPC-UA Disconnected'
        if status_lbl.text != new_status:
            status_lbl.set_text(new_status)

        if connected:
            running = bool(opcua_client.data.get('running', False))
            new_state = 'RUNNING' if running else 'STOPPED'
            if state_badge.text != new_state:
                state_badge.set_text(new_state)
                state_badge.classes(replace='text-green-400' if running else 'text-amber-400', remove='text-grey-5 text-green-400 text-amber-400')
            p_txt = f"{float(opcua_client.data.get('pressure', 0.0)):.1f} kPa"
            t_txt = f"{float(opcua_client.data.get('temperature', 0.0)):.1f} °C"
            h_txt = f"{float(opcua_client.data.get('running_hours', 0.0)):.1f} h"
        else:
            if state_badge.text != 'OFFLINE':
                state_badge.set_text('OFFLINE')
                state_badge.classes(replace='text-grey-5', remove='text-green-400 text-amber-400')
            p_txt, t_txt, h_txt = '--- kPa', '--- °C', '--- h'

        if pres_lbl.text != p_txt:
            pres_lbl.set_text(p_txt)
        if temp_lbl.text != t_txt:
            temp_lbl.set_text(t_txt)
        if hrs_lbl.text != h_txt:
            hrs_lbl.set_text(h_txt)

    update_compressor()
    ui.timer(1.0, update_compressor)
