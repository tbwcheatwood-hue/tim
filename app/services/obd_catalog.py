"""Telemetry and Interface Module (T.I.M.) — generic Mode 01 PID catalogue.

One place that says what each generic PID is called, what unit it carries and
what a reasonable range looks like. The unit strings are the same ones
``app.db.UNIT_BY_PID`` writes into recorded samples, so a card, a graph and a
CSV export all agree.

Only generic OBD-II lives here. Manufacturer-specific signals belong to a
confirmed vehicle profile, never to this table.
"""

from __future__ import annotations

# key, request PID, label, unit, decimal places, group, normal range.
PID_CATALOG: list[dict] = [
    {
        "key": "rpm",
        "obd_pid": "0C",
        "label": "Engine RPM",
        "unit": "rpm",
        "digits": 0,
        "group": "engine",
        "normal_min": 600.0,
        "normal_max": 6500.0,
    },
    {
        "key": "coolant_temp_c",
        "obd_pid": "05",
        "label": "Coolant temperature",
        "unit": "C",
        "digits": 0,
        "group": "engine",
        "normal_min": 75.0,
        "normal_max": 105.0,
    },
    {
        "key": "intake_temp_c",
        "obd_pid": "0F",
        "label": "Intake air temperature",
        "unit": "C",
        "digits": 0,
        "group": "air",
        "normal_min": -20.0,
        "normal_max": 70.0,
    },
    {
        "key": "stft_b1",
        "obd_pid": "06",
        "label": "Short fuel trim, bank 1",
        "unit": "%",
        "digits": 1,
        "group": "fuel",
        "normal_min": -10.0,
        "normal_max": 10.0,
    },
    {
        "key": "ltft_b1",
        "obd_pid": "07",
        "label": "Long fuel trim, bank 1",
        "unit": "%",
        "digits": 1,
        "group": "fuel",
        "normal_min": -10.0,
        "normal_max": 10.0,
    },
    {
        "key": "o2_b1s1_v",
        "obd_pid": "14",
        "label": "O2 sensor, bank 1 sensor 1",
        "unit": "V",
        "digits": 2,
        "group": "fuel",
        "normal_min": 0.1,
        "normal_max": 0.9,
    },
    {
        "key": "o2_b1s2_v",
        "obd_pid": "15",
        "label": "O2 sensor, bank 1 sensor 2",
        "unit": "V",
        "digits": 2,
        "group": "fuel",
        "normal_min": 0.1,
        "normal_max": 0.9,
    },
    {
        "key": "maf_gs",
        "obd_pid": "10",
        "label": "Mass air flow",
        "unit": "g/s",
        "digits": 2,
        "group": "air",
        "normal_min": 2.0,
        "normal_max": 120.0,
    },
    {
        "key": "timing_advance_deg",
        "obd_pid": "0E",
        "label": "Timing advance",
        "unit": "deg",
        "digits": 1,
        "group": "engine",
        "normal_min": -10.0,
        "normal_max": 45.0,
    },
    {
        "key": "throttle_pct",
        "obd_pid": "11",
        "label": "Throttle position",
        "unit": "%",
        "digits": 0,
        "group": "air",
        "normal_min": 0.0,
        "normal_max": 100.0,
    },
    {
        "key": "load_pct",
        "obd_pid": "04",
        "label": "Calculated load",
        "unit": "%",
        "digits": 0,
        "group": "engine",
        "normal_min": 0.0,
        "normal_max": 100.0,
    },
    {
        "key": "battery_v",
        "obd_pid": "42",
        "label": "Control module voltage",
        "unit": "V",
        "digits": 1,
        "group": "electrical",
        "normal_min": 11.8,
        "normal_max": 15.0,
    },
    {
        "key": "vehicle_speed_kph",
        "obd_pid": "0D",
        "label": "Vehicle speed",
        "unit": "km/h",
        "digits": 0,
        "group": "engine",
        "normal_min": 0.0,
        "normal_max": 200.0,
    },
    {
        "key": "misfire_count",
        # No generic Mode 01 PID reports a raw misfire counter: T.I.M. derives
        # it from the misfire monitor. It is never requested from the adapter.
        "obd_pid": None,
        "label": "Misfire counter",
        "unit": "count",
        "digits": 0,
        "group": "engine",
        "normal_min": 0.0,
        "normal_max": 0.0,
    },
]

BY_KEY: dict[str, dict] = {entry["key"]: entry for entry in PID_CATALOG}

# Request order for a live ELM327: cheap, useful signals first.
REQUEST_ORDER: tuple[str, ...] = tuple(
    entry["key"] for entry in PID_CATALOG if entry["obd_pid"]
)

DEFAULT_PINS: tuple[str, ...] = (
    "rpm",
    "coolant_temp_c",
    "stft_b1",
    "ltft_b1",
    "battery_v",
)


def catalog_entry(key: str) -> dict | None:
    """One catalogue row, or None for a key T.I.M. does not know."""
    entry = BY_KEY.get(str(key))
    return dict(entry) if entry else None


def catalog_payload() -> list[dict]:
    """A copy of the catalogue, safe to hand to a request handler."""
    return [dict(entry) for entry in PID_CATALOG]


def request_pid(key: str) -> str | None:
    """The hex Mode 01 PID for a key, or None when it is derived, not polled."""
    entry = BY_KEY.get(str(key))
    return entry["obd_pid"] if entry else None


def key_for_request_pid(obd_pid: str) -> str | None:
    wanted = str(obd_pid or "").upper()
    for entry in PID_CATALOG:
        if entry["obd_pid"] == wanted:
            return entry["key"]
    return None


def format_value(key: str, value: float | None) -> str:
    """Display string for a card. Missing data is a dash, never a zero."""
    entry = BY_KEY.get(str(key))
    if value is None:
        return "—"
    digits = entry["digits"] if entry else 1
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "—"
