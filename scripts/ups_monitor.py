#!/usr/bin/env python3
import time
import logging
import subprocess
import os
import signal
import threading

try:
    from gpiozero import DigitalInputDevice
except ImportError:
    print("gpiozero not installed. Run: sudo apt-get install python3-gpiozero")
    exit(1)

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# Configuration
DI_PIN = 16  # CM4 GPIO 16 (DI1 on reTerminal DM)
DELAY_SECONDS = 5.0  # Ignore industrial noise/voltage dips shorter than 5s
PULL_UP = True  # UPS is Open Collector (floating when good)

logging.info(f"Starting interrupt-driven UPS Monitor on GPIO {DI_PIN}")
logging.info("NORMAL State: Pin value == 1")
logging.info("POWER FAIL State: Pin value == 0")

ups_pin = DigitalInputDevice(DI_PIN, pull_up=PULL_UP, bounce_time=0.05)
state_changed = threading.Event()
stop_event = threading.Event()


def _on_edge():
    state_changed.set()


ups_pin.when_activated = _on_edge
ups_pin.when_deactivated = _on_edge


def _handle_signal(signum, frame):
    stop_event.set()
    state_changed.set()


signal.signal(signal.SIGTERM, _handle_signal)
signal.signal(signal.SIGINT, _handle_signal)


def safe_poweroff():
    logging.critical("Initiating safe poweroff sequence!")
    # Gracefully stop Chromium first so it does not record an unclean Wayland disconnect crash
    subprocess.run(['pkill', '-TERM', '-f', '/usr/lib/chromium/chromium'], check=False)
    # CRITICAL: Flush filesystem buffers to protect compressor logs/configs
    os.system("sync")
    time.sleep(1)
    os.system("sync")
    # Initiate clean shutdown. When 24V power is restored by Phoenix Contact STEP-CAP,
    # the reTerminal DM CM4 will automatically power on and boot up cleanly.
    subprocess.run(['sudo', 'shutdown', '-h', 'now'])


try:
    while not stop_event.is_set():
        state_changed.clear()

        if ups_pin.value == 0:
            logging.warning(f"Power failure detected! Waiting {DELAY_SECONDS}s to verify...")
            deadline = time.monotonic() + DELAY_SECONDS
            aborted = False

            while not stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                # Sleep efficiently until either an edge occurs or the debounce window elapses
                state_changed.wait(timeout=remaining)
                state_changed.clear()
                if ups_pin.value != 0:
                    logging.info("Power restored. Shutdown sequence aborted.")
                    aborted = True
                    break

            if not aborted and not stop_event.is_set() and ups_pin.value == 0:
                logging.critical(f"Power failure confirmed for {DELAY_SECONDS}s. Shutting down cleanly.")
                safe_poweroff()
                stop_event.wait(timeout=60)
        else:
            # Sleep at ~0% CPU until a hardware GPIO edge wakes this thread (periodic 60s safety check)
            state_changed.wait(timeout=60.0)
except KeyboardInterrupt:
    logging.info("UPS Monitor stopped by user.")
except Exception as e:
    logging.error(f"UPS Monitor error: {e}")
finally:
    ups_pin.close()