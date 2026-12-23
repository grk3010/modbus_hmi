import hashlib
import hmac
import json
import os
import secrets
import time
from nicegui import ui, app

from scripts.parsing.sensor_parser import SensorParser
from modbus_client import ModbusClient
from opcua_client import OpcUaClient
from data_logger import DataLogger
from flow_scaling import convert_flow_total_units

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(PROJECT_ROOT, "hmi_settings.json")
STORAGE_SECRET_FILE = os.path.join(PROJECT_ROOT, ".storage_secret")
IODD_DIR = os.path.join(PROJECT_ROOT, "iodd_files")

settings = {"master_type": "NQ-MP8L (8 Ports)"}
settings.update({str(i): "" for i in range(1, 9)})

os.makedirs(IODD_DIR, exist_ok=True)

sensor_parser = SensorParser(iodd_dir=IODD_DIR)
modbus_client = ModbusClient()
opcua_client = OpcUaClient(settings)
data_logger = DataLogger()

# --- Security Helpers (Storage Secret, Salted Password Hashing, Rate Limiting) ---

_LOGIN_FAILURES = {}  # {client_key: (fail_count, lockout_until)}
_MAX_LOGIN_ATTEMPTS = 5
_LOCKOUT_SECONDS = 30


def get_or_create_storage_secret() -> str:
    """Returns a per-device random secret for signing NiceGUI session cookies."""
    if os.path.exists(STORAGE_SECRET_FILE):
        try:
            with open(STORAGE_SECRET_FILE, "r") as f:
                secret = f.read().strip()
            if len(secret) >= 32:
                return secret
        except Exception as e:
            print(f"Warning: could not read storage secret: {e}")

    secret = secrets.token_urlsafe(48)
    tmp_path = STORAGE_SECRET_FILE + ".tmp"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(secret + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, STORAGE_SECRET_FILE)
    return secret


def hash_password(plaintext: str) -> str:
    """Hashes a password using scrypt with a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(plaintext.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def _is_hashed_password(stored: str) -> bool:
    return isinstance(stored, str) and stored.startswith("scrypt$") and stored.count("$") == 2


def verify_config_password(candidate: str) -> bool:
    """Constant-time password check supporting salted scrypt hashes and legacy plaintext fallback."""
    if not isinstance(candidate, str):
        return False
    stored = settings.get("config_password", "admin")
    if _is_hashed_password(stored):
        try:
            _, salt_hex, hash_hex = stored.split("$", 2)
            salt = bytes.fromhex(salt_hex)
            expected = bytes.fromhex(hash_hex)
            actual = hashlib.scrypt(candidate.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=len(expected))
            return hmac.compare_digest(actual, expected)
        except Exception:
            return False
    return hmac.compare_digest(candidate.encode("utf-8"), str(stored).encode("utf-8"))


def set_config_password(plaintext: str) -> None:
    """Stores a newly hashed password in settings (does not persist until save_settings)."""
    settings["config_password"] = hash_password(plaintext)


def get_client_ip(client=None) -> str:
    try:
        c = client or ui.context.client
        if c and getattr(c, "request", None) and c.request.client:
            return c.request.client.host or "unknown"
    except Exception:
        pass
    return "unknown"


def is_local_kiosk_client(client=None) -> bool:
    """True only when connected directly from the local kiosk browser on loopback."""
    host = get_client_ip(client)
    return host in ("127.0.0.1", "::1", "localhost")


def is_authenticated() -> bool:
    try:
        return app.storage.user.get("authenticated_until", 0) >= time.time()
    except Exception:
        return False


def can_control_hardware(client=None) -> bool:
    """Allows hardware actuation on the local touchscreen or for authenticated remote operators."""
    return is_local_kiosk_client(client) or is_authenticated()


def check_login_rate_limit(client_key: str) -> float:
    """Returns remaining lockout seconds (>0 if currently locked out, else 0.0)."""
    count, lockout_until = _LOGIN_FAILURES.get(client_key, (0, 0.0))
    now = time.time()
    if lockout_until > now:
        return lockout_until - now
    return 0.0


def record_login_failure(client_key: str) -> float:
    """Records a failed login attempt and returns lockout duration if threshold reached."""
    count, _ = _LOGIN_FAILURES.get(client_key, (0, 0.0))
    count += 1
    if count >= _MAX_LOGIN_ATTEMPTS:
        lockout_until = time.time() + _LOCKOUT_SECONDS
        _LOGIN_FAILURES[client_key] = (0, lockout_until)
        return float(_LOCKOUT_SECONDS)
    _LOGIN_FAILURES[client_key] = (count, 0.0)
    return 0.0


def clear_login_failures(client_key: str) -> None:
    _LOGIN_FAILURES.pop(client_key, None)


def _write_settings_file():
    tmp_file = SETTINGS_FILE + ".tmp"
    fd = os.open(tmp_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_file, SETTINGS_FILE)


def load_settings():
    migrated_pw = False
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r") as f:
                loaded = json.load(f)
                settings.update(loaded)
        except Exception as e:
            print(f"Error loading settings: {e}")

    # Auto-migrate any legacy plaintext password to a salted scrypt hash
    stored_pw = settings.get("config_password")
    if stored_pw and not _is_hashed_password(stored_pw):
        settings["config_password"] = hash_password(str(stored_pw))
        migrated_pw = True

    if migrated_pw:
        try:
            _write_settings_file()
        except Exception as e:
            print(f"Warning: could not persist migrated password hash: {e}")

    # Apply configured database storage path dynamically
    db_path = settings.get("db_storage_path", "")
    if db_path:
        data_logger.update_db_path(db_path, migrate=False)

    # Ensure multi-master configuration structure is normalized
    normalize_masters()


def ports_for_master_type(master_type: str) -> int:
    """Returns physical port count (4 or 8) for a Keyence IO-Link master type string."""
    mtype = str(master_type or "")
    if "4" in mtype or "NQ-EP4" in mtype:
        return 4
    return 8


def normalize_masters(masters_list: list | None = None) -> list[dict]:
    """
    Normalizes configured IO-Link masters into a sequential, non-overlapping list
    and keeps legacy `master_ip`/`master_type` and port keys synchronized.
    """
    raw_list = settings.get("masters") if masters_list is None else masters_list
    if not isinstance(raw_list, list) or not raw_list:
        raw_list = [{
            "ip": settings.get("master_ip", "127.0.0.1") or "127.0.0.1",
            "type": settings.get("master_type", "NQ-MP8L (8 Ports)") or "NQ-MP8L (8 Ports)",
            "byte_swap": bool(settings.get("byte_swap", False)),
            "word_swap": bool(settings.get("word_swap", False)),
        }]

    normalized = []
    cursor = 1
    for idx, entry in enumerate(raw_list, start=1):
        if not isinstance(entry, dict):
            continue
        ip_str = str(entry.get("ip") or "127.0.0.1").strip() or "127.0.0.1"
        mtype = str(entry.get("type") or "NQ-MP8L (8 Ports)").strip() or "NQ-MP8L (8 Ports)"
        num_ports = ports_for_master_type(mtype)
        normalized.append({
            "id": len(normalized) + 1,
            "ip": ip_str,
            "type": mtype,
            "ports": num_ports,
            "start_port": cursor,
            "byte_swap": bool(entry.get("byte_swap", False)),
            "word_swap": bool(entry.get("word_swap", False)),
        })
        cursor += num_ports

    if not normalized:
        return normalize_masters([{
            "ip": "127.0.0.1",
            "type": "NQ-MP8L (8 Ports)",
        }])

    settings["masters"] = normalized
    settings["master_ip"] = normalized[0]["ip"]
    settings["master_type"] = normalized[0]["type"]

    total_ports = cursor - 1
    for p in range(1, total_ports + 1):
        settings.setdefault(str(p), "")

    return normalized


def get_configured_masters() -> list[dict]:
    """Returns the normalized list of configured IO-Link masters."""
    return normalize_masters()


def get_total_ports() -> int:
    """Returns total logical ports across all configured masters (minimum 4)."""
    return max(4, sum(m["ports"] for m in get_configured_masters()))


def resolve_port_master(global_port: int) -> tuple[dict | None, int]:
    """Resolves a logical global port (1..N) to (master_dict, local_port 1..4/8)."""
    for m in get_configured_masters():
        start = m["start_port"]
        if start <= global_port < start + m["ports"]:
            return m, (global_port - start + 1)
    return None, 0


load_settings()


def save_settings(notify: bool = True):
    _write_settings_file()
    if notify:
        ui.notify("Settings saved!", type="positive")

def get_effective_units(port_num):
    if settings.get(f"{port_num}_override_units", False):
        temp_unit = settings.get(f"{port_num}_temp_unit", "°C")
        pres_unit = settings.get(f"{port_num}_pres_unit", "kPa")
        flow_unit = settings.get(f"{port_num}_flow_unit", "L/min")
    else:
        temp_unit = settings.get("global_temp_unit", "°C")
        pres_unit = settings.get("global_pres_unit", "kPa")
        flow_unit = settings.get("global_flow_unit", "L/min")
    return temp_unit, pres_unit, flow_unit

def apply_unit_scaling(val, v_type, port_num):
    # Total flow is a volume. Convert L/ft³/gal independently of the rate-unit path.
    if v_type == 'flow_total':
        _, _, flow_u = get_effective_units(port_num)
        return convert_flow_total_units(
            val,
            rescale=bool(settings.get(f"{port_num}_rescale", False)),
            scale_from=settings.get(f"{port_num}_scale_from_flow_total", ""),
            flow_unit=flow_u,
        )

    if not settings.get(f"{port_num}_rescale", False):
        return val
        
    start_u = settings.get(f"{port_num}_scale_from_{v_type}", "")
    temp_u, pres_u, flow_u = get_effective_units(port_num)
    
    if v_type == 'temp': target_u = temp_u
    elif v_type == 'pres': target_u = pres_u
    elif v_type == 'flow': target_u = flow_u
    else: return val

    if not start_u or not target_u or start_u == target_u:
        return val

    if v_type == 'temp':
        if start_u == '°F' and target_u == '°C': return (val - 32) / 1.8
        elif start_u == '°C' and target_u == '°F': return (val * 1.8) + 32

    if v_type == 'pres':
        kpa = val
        if start_u == 'MPa': kpa = val * 1000
        elif start_u == 'psi': kpa = val * 6.89476
        elif start_u == 'bar': kpa = val * 100
        
        if target_u == 'MPa': return kpa / 1000
        elif target_u == 'psi': return kpa / 6.89476
        elif target_u == 'bar': return kpa / 100
        return kpa

    if v_type == 'flow':
        lpm = val
        if start_u == 'CFM': lpm = val * 28.3168
        
        if target_u == 'CFM': return lpm / 28.3168
        return lpm
        
    return val
