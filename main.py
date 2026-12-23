import asyncio
import os
from nicegui import ui, app

from shared_state import (
    settings,
    modbus_client,
    opcua_client,
    data_logger,
    sensor_parser,
    IODD_DIR,
    get_or_create_storage_secret,
)
from flow_scaling import simulate_raw_flow_total
import pages.dashboard
import pages.sensor
import pages.charts
import pages.config
import pages.compressor

# --- UI Styling ---
# Optimized for Raspberry Pi CM4 VideoCore VI GPU & Capacitive Touchscreen:
# - Removed expensive multi-pass GPU `backdrop-filter: blur()` and `filter: drop-shadow()`
# - Added `touch-action: manipulation` to eliminate 300ms browser tap delay
# - Added immediate hardware-accelerated `:active` press feedback
ui.add_head_html("""
<style>
    *, *::before, *::after {
        touch-action: manipulation;
        -webkit-tap-highlight-color: transparent;
    }
    body {
        background-color: #121212;
        color: #e0e0e0;
        font-family: 'Inter', sans-serif;
        user-select: none;
        -webkit-user-select: none;
    }
    .q-btn {
        min-height: 60px;
        min-width: 60px;
        font-weight: bold;
        transition: transform 0.06s ease-out, background-color 0.1s ease-out !important;
        will-change: transform;
    }
    .q-btn:active {
        transform: scale(0.95) !important;
    }
    .dashboard-card {
        background: #1e1e1e;
        border: 1px solid #333;
        border-radius: 12px;
        box-shadow: 0 4px 6px rgba(0,0,0,0.45);
        padding: 20px;
    }
    .value-highlight {
        font-size: 2rem;
        font-weight: bold;
        color: #4CAF50;
    }
    .interactive-element {
        transition: transform 0.12s ease-out;
        will-change: transform;
    }
    .interactive-element:hover {
        transform: scale(1.08);
        z-index: 100 !important;
    }
    .interactive-element:active {
        transform: scale(0.94);
    }
    .compressor-zone {
        border-radius: 20px;
        transition: opacity 0.15s ease-out, border-color 0.15s ease-out;
        border: 2px solid transparent;
        background: radial-gradient(circle at center, rgba(255,255,255,0.1) 0%, transparent 60%);
        opacity: 0;
    }
    .compressor-zone:hover, .compressor-zone:active {
        opacity: 1;
        border: 2px solid #20c997;
        cursor: pointer;
    }
    .live-badge {
        background: rgba(18, 18, 18, 0.92);
        padding: 4px 8px;
        border-radius: 8px;
        font-size: 14px;
        font-weight: bold;
        color: #fff;
        border: 1px solid rgba(255,255,255,0.12);
    }
</style>
""", shared=True)

# Serve extracted images
os.makedirs(IODD_DIR, exist_ok=True)
app.add_static_files('/iodd_assets', os.path.abspath(IODD_DIR))

async def data_logging_loop():
    while True:
        try:
            is_enabled = settings.get("enable_logging", False)
            interval = float(settings.get("logging_interval", 10.0))
            if interval < 1.0: interval = 1.0

            if is_enabled:
                batch_to_log = []
                for port_str, product_id in settings.items():
                    if not port_str.isdigit() or not product_id:
                        continue
                        
                    port_num = int(port_str)
                    is_sim = settings.get("use_simulation", False)
                    data_to_log = None

                    if is_sim:
                        import random
                        if "MP-F" in product_id:
                            data_to_log = {
                                '1FlowInst': random.uniform(10, 500) * 10,
                                '1FlowTotal': simulate_raw_flow_total(random.uniform(100, 5000)),
                                '1Pressure': random.uniform(50, 800),
                                '1Temperature': random.uniform(200, 800),
                                '1Humidity': random.uniform(300, 700)
                            }
                        elif "GP-M" in product_id:
                            data_to_log = {
                                'Pressure': random.uniform(0, 5000),
                                'Temp': random.uniform(200, 800)
                            }
                    else:
                        if modbus_client.port_status.get(port_num, False):
                            data_to_log = modbus_client.port_data.get(port_num, {})

                    if data_to_log:
                        batch_to_log.append((port_num, product_id, data_to_log))

                if batch_to_log:
                    await data_logger.log_batch_async(batch_to_log)
                        
            await asyncio.sleep(interval)
        except Exception as e:
            print(f"Logging loop error: {e}")
            await asyncio.sleep(5)

# Run the Modbus polling in the background when the app starts
app.on_startup(lambda: asyncio.create_task(data_logging_loop()))

async def data_pruning_loop():
    while True:
        try:
            retention_days = float(settings.get("data_retention_days", 7.0))
            if retention_days > 0:
                await data_logger.prune_old_data_async(retention_days)
        except Exception as e:
            print(f"Pruning loop error: {e}")
        # Run pruning check every hour (3600 seconds)
        await asyncio.sleep(3600)

app.on_startup(lambda: asyncio.create_task(data_pruning_loop()))

app.on_startup(lambda: asyncio.create_task(modbus_client.poll_ports(settings, sensor_parser)))
if opcua_client:
    app.on_startup(lambda: asyncio.create_task(opcua_client.connect_and_poll()))

if __name__ in {"__main__", "__mp_main__"}:
    ui.run(
        host='0.0.0.0',
        port=8080,
        dark=True,
        title='Industrial HMI',
        storage_secret=get_or_create_storage_secret(),
        binding_refresh_interval=0.25,
        reload=False,
    )
