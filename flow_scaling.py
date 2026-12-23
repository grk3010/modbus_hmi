"""MP-F accumulated-flow resolution scaling and volume-unit conversion.

Keyence MP-F IODD (MP-F10/F20/F80, 2023-04-10) defines:
- Process data ``1FlowTotal``: 32-bit Accumulated Flow, no gradient/offset
- ISDU index 2009 ``Reso_Accumulated Flow``: 0=0.001, 1=0.01, 2=0.1, 3=1
  (default 0). Engineering volume = raw count * resolution.
- Index 2008 ``Reso_Instant.Flow`` applies to instantaneous flow, not total.
- Flow unit is IODD index 3000 subindex 13 (EtherNet/IP parameter 3012).
"""

from __future__ import annotations

# ISDU index for live accumulated-flow communication resolution.
ISDU_ACCUM_FLOW_RESO_INDEX = 2009

# IODD defaultValue for index 2009.
DEFAULT_ACCUM_FLOW_RESO_CODE = 0

# Index 2009 enumeration from the MP-F IODD (L example: litres).
ACCUM_FLOW_RESO_FACTORS = {
    0: 0.001,
    1: 0.01,
    2: 0.1,
    3: 1.0,
}

DEFAULT_ACCUM_FLOW_RESO_FACTOR = ACCUM_FLOW_RESO_FACTORS[DEFAULT_ACCUM_FLOW_RESO_CODE]

# NIST: 1 ft³ = 28.316846592 L, 1 US gal = 3.785411784 L
LITERS_PER_FT3 = 28.316846592
LITERS_PER_GAL = 3.785411784

VOLUME_UNITS = ("L", "ft³", "gal")


def accum_resolution_factor(code) -> float:
    """Return the engineering multiplier for an index-2009 resolution code."""
    try:
        code_int = int(code)
    except (TypeError, ValueError):
        return DEFAULT_ACCUM_FLOW_RESO_FACTOR
    return ACCUM_FLOW_RESO_FACTORS.get(code_int, DEFAULT_ACCUM_FLOW_RESO_FACTOR)


def parse_isdu_uint8(value):
    """Parse a CIP ISDU payload into an unsigned 8-bit integer, or None."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value <= 255 else None
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        if not raw:
            return None
        return raw[0]
    return None


def apply_accum_resolution(raw_val, resolution_factor=None) -> float:
    """Convert a raw ``1FlowTotal`` count into engineering volume."""
    try:
        raw = float(raw_val or 0.0)
    except (TypeError, ValueError):
        raw = 0.0
    factor = DEFAULT_ACCUM_FLOW_RESO_FACTOR if resolution_factor is None else float(resolution_factor)
    if factor <= 0:
        factor = DEFAULT_ACCUM_FLOW_RESO_FACTOR
    return raw * factor


def simulate_raw_flow_total(engineering_volume, resolution_factor=None) -> float:
    """Encode a simulated engineering total as a raw MP-F count."""
    factor = DEFAULT_ACCUM_FLOW_RESO_FACTOR if resolution_factor is None else float(resolution_factor)
    if factor <= 0:
        factor = DEFAULT_ACCUM_FLOW_RESO_FACTOR
    return float(engineering_volume) / factor


def volume_unit_for_flow_unit(flow_unit) -> str:
    """Map a flow-rate display unit to the matching accumulated-volume unit."""
    unit = str(flow_unit or "")
    if unit in ("CFM", "ft³", "ft3", "ft^3"):
        return "ft³"
    if unit in ("gal", "gal/min", "GPM"):
        return "gal"
    return "L"


def normalize_volume_unit(unit) -> str:
    text = str(unit or "").strip()
    if text in ("ft3", "ft^3", "CFM"):
        return "ft³"
    if text in ("l", "liter", "litre", "liters", "litres"):
        return "L"
    if text in VOLUME_UNITS:
        return text
    return "L"


def volume_to_liters(val, unit) -> float:
    unit = normalize_volume_unit(unit)
    amount = float(val)
    if unit == "ft³":
        return amount * LITERS_PER_FT3
    if unit == "gal":
        return amount * LITERS_PER_GAL
    return amount


def liters_to_volume(liters, unit) -> float:
    unit = normalize_volume_unit(unit)
    amount = float(liters)
    if unit == "ft³":
        return amount / LITERS_PER_FT3
    if unit == "gal":
        return amount / LITERS_PER_GAL
    return amount


def convert_volume(val, from_unit, to_unit) -> float:
    """Convert a volume between L, ft³, and gal."""
    src = normalize_volume_unit(from_unit)
    dst = normalize_volume_unit(to_unit)
    if src == dst:
        return float(val)
    return liters_to_volume(volume_to_liters(val, src), dst)


def convert_flow_total_units(val, rescale, scale_from, flow_unit) -> float:
    """
    Convert a resolution-scaled total-flow value into the display volume unit.

    Native engineering volume after index-2009 scaling is treated as litres
    (sensor default flow unit L/min). When rescale is enabled, ``scale_from``
    (L / ft³ / gal) is the source volume unit.
    """
    source = normalize_volume_unit(scale_from) if rescale and scale_from else "L"
    target = volume_unit_for_flow_unit(flow_unit)
    return convert_volume(val, source, target)


def format_total_flow(val, volume_unit, resolution_factor=None) -> str:
    """Format a total-flow reading with a volume unit and sensible decimals."""
    factor = DEFAULT_ACCUM_FLOW_RESO_FACTOR if resolution_factor is None else float(resolution_factor)
    unit = normalize_volume_unit(volume_unit)
    if factor <= 0.001:
        decimals = 3
    elif factor <= 0.01:
        decimals = 2
    elif factor <= 0.1:
        decimals = 1
    else:
        decimals = 1
    if unit != "L":
        decimals = max(decimals, 3)
    return f"{round(float(val), decimals):.{decimals}f} {unit}"
