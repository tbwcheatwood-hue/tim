"""Telemetry and Interface Module (T.I.M.) — pure rules for garage diagnostics.

Nothing here touches the database, the network or the event loop. The rules
answer three questions the Diagnose workspace must never guess at:

* which monitors exist for a spark-ignition or a compression-ignition vehicle,
* whether a Mode 06 scale identifier can be decoded at all,
* whether a value against its limits is a comparison we can trust.

Where the standard leaves room for a manufacturer, the answer is "unknown",
not a made-up number.
"""

from __future__ import annotations

# Non-continuous monitors, PID 01 bytes C/D bit order (SAE J1979 Annex B).
# Bit 4 was the A/C refrigerant monitor and is the GPF monitor in current
# revisions, so the label names both instead of guessing for one engine.
MONITOR_LABELS: dict[str, list[tuple[str, str]]] = {
    "spark": [
        ("catalyst", "Catalyst"),
        ("heated_catalyst", "Heated catalyst"),
        ("evaporative", "Evaporative system"),
        ("secondary_air", "Secondary air system"),
        ("ac_refrigerant_or_gpf", "A/C refrigerant / GPF"),
        ("o2_sensor", "Oxygen sensor"),
        ("o2_heater", "Oxygen sensor heater"),
        ("egr_vvt", "EGR and/or VVT system"),
    ],
    "compression": [
        ("nmhc_catalyst", "NMHC catalyst"),
        ("nox_aftertreatment", "NOx aftertreatment"),
        ("boost_pressure", "Boost pressure control"),
        ("exhaust_gas_sensor", "Exhaust gas sensor"),
        ("dpf", "Particulate filter"),
        ("egr_vvt", "EGR and/or VVT system"),
    ],
}

# Continuous monitors are shared by both ignition types.
CONTINUOUS_MONITORS: list[tuple[str, str]] = [
    ("misfire", "Misfire"),
    ("fuel_system", "Fuel system"),
    ("components", "Comprehensive components"),
]

# Engineering units we are willing to compare against a limit. A row with any
# other unit is reported, but never scored.
KNOWN_UNITS: set[str] = {
    "%", "ms", "s", "V", "A", "rpm", "g/s", "kPa", "C", "count", "km/h", "Nm", "deg",
}

# Mode 06 unit-and-scaling ids (ISO 15765-4 Annex E) we can justify.
# Anything else decodes to (None, None): unknown, not zero.
SCALE_TABLE: dict[str, tuple[float, str | None]] = {
    "0x01": (1.0, None),
    "0x02": (0.1, None),
    "0x03": (0.01, None),
    "0x08": (0.01, "km/h"),
    "0x0a": (0.000122, "V"),
    "0x10": (1.0, "ms"),
    "0x24": (1.0, "count"),
    "0x2f": (0.01, "%"),
    "0x8b": (0.001, "V"),
    "0xb0": (0.003052, "%"),
}

RESERVED_SCALES = {"0x00", "0xff"}


def normalise_scale(scale_id) -> str | None:
    """Returns a lowercase ``0xNN`` key, or None when it is not a byte."""
    if scale_id is None or isinstance(scale_id, bool):
        return None
    if isinstance(scale_id, int):
        if 0 <= scale_id <= 0xFF:
            return f"0x{scale_id:02x}"
        return None
    text = str(scale_id).strip().lower()
    if not text:
        return None
    try:
        value = int(text, 16)
    except ValueError:
        return None
    if not 0 <= value <= 0xFF:
        return None
    return f"0x{value:02x}"


def is_signed_scale(scale_id) -> bool:
    """True for 0x80..0xFE: the scale id doubles as a signed-range flag."""
    key = normalise_scale(scale_id)
    if key is None:
        return False
    value = int(key, 16)
    return 0x80 <= value <= 0xFE


def decode_scale(scale_id, raw) -> tuple[float | None, str | None]:
    """Converts a raw Mode 06 value with its scaling id.

    Reserved or unknown ids return ``(None, None)`` so the caller shows the raw
    bytes rather than a wrong engineering value.
    """
    key = normalise_scale(scale_id)
    if key is None or key in RESERVED_SCALES:
        return None, None
    entry = SCALE_TABLE.get(key)
    if entry is None:
        return None, None
    if raw is None:
        return None, entry[1]
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None, entry[1]
    return number * entry[0], entry[1]


def limit_comparison(value, min_limit, max_limit) -> str:
    """Scores one value against its reported limits.

    ``incomplete`` means the ECU did not report a usable limit (J1979 reports an
    un-run test with zero value and zero limits, which is not a pass).
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "incomplete"
    low = _optional_float(min_limit)
    high = _optional_float(max_limit)
    has_low = low is not None and low != 0.0
    has_high = high is not None and high != 0.0
    if not has_low and not has_high:
        return "incomplete"
    if has_low and number < low:
        return "fail"
    if has_high and number > high:
        return "fail"
    return "pass"


def _optional_float(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def monitors_for(ignition: str | None) -> list[tuple[str, str]]:
    """Continuous monitors first, then the non-continuous set for the engine."""
    standard = "compression" if ignition == "compression" else "spark"
    return CONTINUOUS_MONITORS + MONITOR_LABELS[standard]


def near_limit(value, min_limit, max_limit, fraction: float = 0.02) -> bool:
    """True when a passing value sits within ``fraction`` of a real limit.

    Only meaningful for a trustworthy row: the caller checks that first.
    """
    number = _optional_float(value)
    if number is None:
        return False
    for limit in (_optional_float(min_limit), _optional_float(max_limit)):
        if limit is None or limit == 0.0:
            continue
        if limit == 0.0:
            continue
        span = abs(number - limit) / abs(limit)
        if span <= fraction:
            return True
    return False
