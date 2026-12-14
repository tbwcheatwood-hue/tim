"""Telemetry and Interface Module (T.I.M.) — driveway OBD-II fault simulator.

Curves are deterministic functions of time and load so tests and the HUD
agree. Sensor noise is a bounded sinusoid, not a random unseeded source.

Scenario names come in two families: the original showcase ids
(``healthy_idle``, ``vacuum_leak_p0171``, ...) and the HIL fault-injection ids
(``normal``, ``vacuum_leak``, ``o2_sensor_dead``, ``coolant_overheat``,
``random_misfire``, ``adapter_drop``). Both are first-class; the older ids stay
so saved links and existing tests keep working.
"""

from __future__ import annotations

import math

PID_KEYS = (
    "rpm",
    "coolant_temp_c",
    "intake_temp_c",
    "stft_b1",
    "ltft_b1",
    "o2_b1s1_v",
    "o2_b1s2_v",
    "maf_gs",
    "timing_advance_deg",
    "throttle_pct",
    "load_pct",
    "battery_v",
    "vehicle_speed_kph",
    "misfire_count",
)

SCENARIOS: dict[str, str] = {
    "healthy_idle": "Normal warm idle, closed-loop O2 switching, trims within ±3%.",
    "vacuum_leak_p0171": "High STFT/LTFT (+16% to +22%) at idle that drops under load, triggering P0171.",
    "misfire_cyl3_p0303": "Rough RPM dip, timing retard, and uneven O2, triggering P0303.",
    "overheating_thermostat_p0128": "Coolant temperature climbing past 108 C with load correlation, triggering P0128.",
    "lazy_o2_sensor_p0133": "Sluggish Bank 1 Sensor 1 voltage and loose fuel-trim control, triggering P0133.",
    "normal": "Nominal closed-loop idle and cruise. No stored codes.",
    "vacuum_leak": "Unmetered air: STFT +18% and LTFT +14% at idle, P0171.",
    "o2_sensor_dead": "Bank 1 Sensor 1 flatlines at 0.45 V with no switching, P0134.",
    "coolant_overheat": "Coolant ramps to 115 C under load, P0217.",
    "random_misfire": "RPM jitter with a rising misfire count, P0300.",
    "adapter_drop": "The serial adapter drops out and auto-reconnects, as a real ELM327 does.",
    "low_battery": "Parked with the engine off: the adapter reads 11.7 V, so parked polling pauses on low voltage.",
}

# Scenarios that simulate the link itself, not the engine.
LINK_SCENARIOS = ("adapter_drop",)


def drive_load(t: float) -> float:
    """Idle, a throttle blip, then a short highway-cruise slice on an 8 second loop."""
    phase = t % 8.0
    if phase < 4.0:
        return 0.06
    if phase < 5.2:
        return 0.42 + 0.08 * math.sin((phase - 4.0) * 8.0)
    return 0.78


def _noise(t: float, amp: float, salt: float) -> float:
    return amp * math.sin(t * 12.7 + salt) * math.sin(t * 3.1 + salt * 0.5)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def sample_scenario(scenario: str, t: float, load: float | None = None) -> dict:
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario}")
    if load is None:
        load = drive_load(t)
    load = _clamp(float(load), 0.0, 1.0)
    t = float(t)

    rpm = 780.0 + load * 2500.0
    coolant = 91.0 + 1.4 * math.sin(t * 0.25) + load * 3.0
    intake = 33.0 + load * 11.0 + _noise(t, 0.3, 1.0)
    stft = 1.3 * math.sin(t * 2.2) + _noise(t, 0.15, 2.0)
    ltft = 0.6 * math.sin(t * 0.45)
    o2 = 0.82 if math.sin(2 * math.pi * 1.5 * t) >= 0 else 0.14
    o2 += _noise(t, 0.015, 3.0)
    o2_down = 0.70 + 0.02 * math.sin(t * 0.8)
    timing = 11.0 + load * 16.0 + _noise(t, 0.2, 4.0)
    battery = 14.15 - load * 0.4
    misfire_count = 0
    dtcs: list[str] = []

    if scenario in {"vacuum_leak_p0171", "vacuum_leak"}:
        # The showcase id leans on the learned trim (+18.5 / +17.2); the HIL id
        # matches its brief exactly: STFT about +18%, LTFT about +14% at idle.
        idle_stft = 18.5 if scenario == "vacuum_leak_p0171" else 18.0
        idle_ltft = 17.2 if scenario == "vacuum_leak_p0171" else 14.0
        if load < 0.25:
            stft = idle_stft + 1.1 * math.sin(t * 2.0)
            ltft = idle_ltft + 0.5 * math.sin(t * 0.7)
        else:
            stft = idle_stft - 16.0 * load
            ltft = idle_ltft - 10.0 * load
        rpm += 90.0 * (1.0 - load)
        o2 = 0.22 if math.sin(2 * math.pi * 1.1 * t) >= -0.2 else 0.62
        dtcs = ["P0171"]
    elif scenario == "misfire_cyl3_p0303":
        phase = (t * 2.0) % 1.0
        dip = 180.0 if phase < 0.12 else 0.0
        rpm = 800.0 + load * 1900.0 - dip
        timing = 3.2 + 0.4 * math.sin(t)
        o2 = 0.55 + 0.28 * math.sin(2 * math.pi * 3.5 * t)
        o2_down = 0.48 + 0.08 * math.sin(2 * math.pi * 1.2 * t)
        stft = 6.0 * math.sin(t * 5.0)
        ltft = 4.0
        battery = 13.45 if dip else 14.0 - load * 0.3
        misfire_count = 3 if phase < 0.12 else 0
        dtcs = ["P0303"]
    elif scenario == "overheating_thermostat_p0128":
        coolant = 86.0 + t * 1.25 + load * 8.0
        timing = 12.0 + load * 10.0 - max(0.0, coolant - 100.0) * 0.35
        if coolant >= 108.0:
            dtcs = ["P0128"]
    elif scenario == "lazy_o2_sensor_p0133":
        o2 = 0.48 + 0.10 * math.sin(2 * math.pi * 0.12 * t)
        o2_down = 0.66
        stft = 8.0 * math.sin(2 * math.pi * 0.1 * t)
        ltft = 5.0 * math.sin(2 * math.pi * 0.05 * t)
        dtcs = ["P0133"]
    elif scenario == "o2_sensor_dead":
        # A dead upstream sensor sits on its bias voltage and never switches, so
        # the loop falls back to open-loop trim and the downstream sensor reads
        # a steady catalyst outlet.
        o2 = 0.45
        o2_down = 0.62 + _noise(t, 0.01, 5.0)
        stft = 2.0 * math.sin(t * 0.4)
        ltft = -4.0 + 0.8 * math.sin(t * 0.2)
        dtcs = ["P0134"]
    elif scenario == "coolant_overheat":
        coolant = min(115.0, 92.0 + t * 1.8 + load * 6.0)
        timing = 12.0 + load * 10.0 - max(0.0, coolant - 104.0) * 0.5
        if coolant >= 112.0:
            dtcs = ["P0217"]
    elif scenario == "random_misfire":
        jitter = 120.0 * math.sin(t * 9.3) * math.sin(t * 2.1 + 0.7)
        rpm = 820.0 + load * 2100.0 + jitter
        timing = 6.0 + load * 6.0 - abs(jitter) * 0.01
        o2 = 0.45 + 0.3 * math.sin(2 * math.pi * 2.8 * t + math.sin(t * 3.0))
        stft = 4.0 * math.sin(t * 3.3)
        ltft = 3.1 + 0.6 * math.sin(t * 0.3)
        misfire_count = int(max(0.0, t * 4.0 + 2.0 * math.sin(t * 5.0)))
        dtcs = ["P0300"]
    elif scenario == "adapter_drop":
        # Engine data stays nominal; the session layer drops the link itself.
        pass
    elif scenario == "low_battery":
        # Parked, ignition on, engine off: a resting battery at the socket.
        rpm = 0.0
        load = 0.0
        coolant = 28.0
        intake = 24.0
        battery = 11.7
        timing = 0.0
        throttle = 0.0
        stft = 0.0
        ltft = 0.0
        o2 = 0.45
        o2_down = 0.45
    elif scenario not in {"normal", "healthy_idle"}:
        # healthy_idle and normal use the baseline curve computed above.
        raise ValueError(f"Unhandled scenario: {scenario}")

    o2 = _clamp(o2, 0.02, 0.98)
    o2_down = _clamp(o2_down, 0.02, 0.98)
    throttle = 2.5 + load * 78.0
    maf = 2.2 + load * 34.0 + max(0.0, rpm - 700.0) / 450.0
    speed = load * 112.0
    pids = {
        "rpm": round(rpm, 1),
        "coolant_temp_c": round(coolant, 2),
        "intake_temp_c": round(intake, 2),
        "stft_b1": round(stft, 2),
        "ltft_b1": round(ltft, 2),
        "o2_b1s1_v": round(o2, 3),
        "o2_b1s2_v": round(o2_down, 3),
        "maf_gs": round(maf, 2),
        "timing_advance_deg": round(timing, 2),
        "throttle_pct": round(throttle, 2),
        "load_pct": round(load * 100.0, 2),
        "battery_v": round(battery, 2),
        "vehicle_speed_kph": round(speed, 1),
        "misfire_count": int(misfire_count),
    }
    missing = [key for key in PID_KEYS if key not in pids]
    if missing:
        raise RuntimeError(f"Simulator omitted PIDs: {missing}")
    return {"pids": pids, "dtcs": dtcs, "pending_dtcs": []}


# ------------------------------------------------------- capabilities ----
#
# A real ECU answers a capability question before it answers a value question.
# These fixtures let the whole app be exercised with no car, and they are the
# only place the simulator states what it claims to support.

_SUPPORTED = list(PID_KEYS)
_MONITOR_NAMES = (
    "misfire",
    "fuel_system",
    "components",
    "catalyst",
    "evap",
    "o2_sensor",
    "o2_heater",
    "egr",
)

VOLTAGE_BY_SCENARIO: dict[str, float] = {
    "healthy_idle": 13.9,
    "vacuum_leak_p0171": 13.8,
    "misfire_cyl3_p0303": 13.6,
    "overheating_thermostat_p0128": 13.4,
    "lazy_o2_sensor_p0133": 13.9,
    "normal": 13.9,
    "vacuum_leak": 13.8,
    "o2_sensor_dead": 13.9,
    "coolant_overheat": 12.6,
    "random_misfire": 13.5,
    "adapter_drop": 13.9,
    "low_battery": 11.7,
}

_ADAPTER = {
    "name": "ELM327 v1.5 (simulated)",
    "protocol": "ISO 15765-4 CAN (11 bit, 500 kbit/s)",
    "simulated": True,
}


def _monitors(**incomplete: bool) -> dict:
    """Readiness flags, all supported and complete unless named otherwise."""
    monitors = {}
    for name in _MONITOR_NAMES:
        monitors[name] = {"supported": True, "complete": not incomplete.get(name, False)}
    return monitors


_MODE06_BASE: list[dict] = [
    {
        "obdmid": "01",
        "tid": "01",
        "name": "O2 B1S1 period",
        "unit": "ms",
        "scale_id": "0x10",
        "value": 12.4,
        "min_limit": 0.0,
        "max_limit": 40.0,
    },
    {
        "obdmid": "21",
        "tid": "86",
        "name": "Catalyst switch time, bank 1",
        "unit": "ms",
        "scale_id": "0x10",
        "value": 210.0,
        "min_limit": 60.0,
        "max_limit": 400.0,
    },
    {
        # Signed scale id: reading it as unsigned flips a small negative to a
        # huge number, which is why the decoder must honour the sign flag.
        "obdmid": "01",
        "tid": "02",
        "name": "O2 B1S1 trim",
        "unit": "V",
        "scale_id": "0x8B",
        "value": -0.0125,
        "min_limit": -0.05,
        "max_limit": 0.05,
    },
    {
        # 0xFF is reserved: the app must show this row as untrusted, not as a
        # pass or a fail.
        "obdmid": "21",
        "tid": "0B",
        "name": "Manufacturer-defined test",
        "unit": "unknown",
        "scale_id": "0xFF",
        "value": 1.0,
        "min_limit": 0.0,
        "max_limit": 0.0,
    },
]


def capabilities_for(scenario: str) -> dict:
    """What this simulated car claims to support, and what it has stored."""
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario}")

    supported = list(_SUPPORTED)
    unsupported: list[str] = []
    mil = False
    confirmed = 0
    codes = {"stored": [], "pending": [], "permanent": []}
    freeze = None
    monitors = _monitors()
    mode06 = [dict(row) for row in _MODE06_BASE]

    if scenario in {"vacuum_leak_p0171", "vacuum_leak"}:
        mil = True
        confirmed = 1
        codes["stored"] = ["P0171"]
        monitors = _monitors(catalyst=True, evap=True)
        freeze = {
            "code": "P0171",
            "captured_at_offset_s": -3600.0,
            "pids": {
                "rpm": 780.0,
                "coolant_temp_c": 92.0,
                "stft_b1": 18.0,
                "ltft_b1": 14.0,
                "vehicle_speed_kph": 0.0,
                "load_pct": 8.0,
                "battery_v": 13.8,
            },
        }
    elif scenario == "misfire_cyl3_p0303":
        mil = True
        confirmed = 1
        codes["stored"] = ["P0303"]
        codes["pending"] = ["P0303"]
        monitors = _monitors(misfire=True, catalyst=True)
        freeze = {
            "code": "P0303",
            "captured_at_offset_s": -900.0,
            "pids": {
                "rpm": 820.0,
                "coolant_temp_c": 94.0,
                "stft_b1": 5.0,
                "load_pct": 12.0,
                "vehicle_speed_kph": 0.0,
            },
        }
    elif scenario == "random_misfire":
        mil = True
        confirmed = 1
        codes["stored"] = ["P0300"]
        codes["pending"] = ["P0303"]
        monitors = _monitors(misfire=True)
    elif scenario == "overheating_thermostat_p0128":
        mil = True
        confirmed = 1
        codes["stored"] = ["P0128"]
        monitors = _monitors(catalyst=True, evap=True)
    elif scenario == "lazy_o2_sensor_p0133":
        mil = True
        confirmed = 1
        codes["stored"] = ["P0133"]
        monitors = _monitors(catalyst=True)
    elif scenario == "o2_sensor_dead":
        mil = True
        confirmed = 1
        codes["stored"] = ["P0134"]
        monitors = _monitors(catalyst=True)
        unsupported = ["misfire_count"]
    elif scenario == "coolant_overheat":
        mil = True
        confirmed = 1
        codes["stored"] = ["P0217"]
        # A permanent code survives a scan-tool clear; nothing here clears it.
        codes["permanent"] = ["P0217"]
        monitors = _monitors(catalyst=True, evap=True)
    elif scenario == "low_battery":
        # Parked with the key on: the MAF PID is not implemented on this ECU.
        unsupported = ["maf_gs"]
        monitors = _monitors(evap=True)

    if unsupported:
        supported = [key for key in supported if key not in unsupported]

    if scenario == "o2_sensor_dead":
        mode06.append(
            {
                "obdmid": "01",
                "tid": "0A",
                "name": "O2 B1S1 rich-to-lean response",
                "unit": "ms",
                "scale_id": "0x10",
                # Just inside the maximum limit: a near-limit row that the
                # decoder is allowed to compare because units and limits are
                # both known.
                "value": 39.2,
                "min_limit": 0.0,
                "max_limit": 40.0,
            }
        )

    return {
        "scenario": scenario,
        "adapter": dict(_ADAPTER),
        "voltage": VOLTAGE_BY_SCENARIO.get(scenario, 13.9),
        "supported_pids": supported,
        "unsupported_pids": unsupported,
        "mil": mil,
        "confirmed_count": confirmed,
        "codes": {
            "stored": list(codes["stored"]),
            "pending": list(codes["pending"]),
            "permanent": list(codes["permanent"]),
        },
        "freeze_frame": freeze,
        "readiness": {"ignition": "spark", "monitors": monitors},
        "mode06": mode06,
        "captured_at_offset_s": 0.0,
        "source": "simulator",
    }


class DrivewaySimulator:
    def __init__(self, scenario: str = "healthy_idle", hz: float = 8.0) -> None:
        if scenario not in SCENARIOS:
            raise ValueError(f"Unknown scenario: {scenario}")
        self.scenario = scenario
        # tick() divides by the rate, so a zero or negative TIM_OBD_HZ must not
        # reach it.
        self.hz = float(hz) if float(hz or 0) > 0 else 8.0
        self.t = 0.0
        self.dtcs_cleared = False

    def set_scenario(self, scenario: str) -> None:
        if scenario not in SCENARIOS:
            raise ValueError(f"Unknown scenario: {scenario}")
        self.scenario = scenario
        self.dtcs_cleared = False

    def clear_faults(self) -> None:
        self.dtcs_cleared = True

    def tick(self) -> dict:
        sample = sample_scenario(self.scenario, self.t)
        self.t += 1.0 / self.hz
        if self.dtcs_cleared:
            return {"pids": sample["pids"], "dtcs": [], "pending_dtcs": []}
        return sample
