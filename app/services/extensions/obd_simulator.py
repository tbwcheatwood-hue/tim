"""Telemetry and Interface Module (T.I.M.) — driveway OBD-II fault simulator.

Curves are deterministic functions of time and load so tests and the HUD
agree. Sensor noise is a bounded sinusoid, not a random unseeded source.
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
)

SCENARIOS: dict[str, str] = {
    "healthy_idle": "Normal warm idle, closed-loop O2 switching, trims within ±3%.",
    "vacuum_leak_p0171": "High STFT/LTFT (+16% to +22%) at idle that drops under load, triggering P0171.",
    "misfire_cyl3_p0303": "Rough RPM dip, timing retard, and uneven O2, triggering P0303.",
    "overheating_thermostat_p0128": "Coolant temperature climbing past 108 C with load correlation, triggering P0128.",
    "lazy_o2_sensor_p0133": "Sluggish Bank 1 Sensor 1 voltage and loose fuel-trim control, triggering P0133.",
}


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
    dtcs: list[str] = []

    if scenario == "vacuum_leak_p0171":
        if load < 0.25:
            stft = 18.5 + 1.1 * math.sin(t * 2.0)
            ltft = 17.2 + 0.5 * math.sin(t * 0.7)
        else:
            stft = 18.5 - 16.0 * load
            ltft = 17.2 - 10.0 * load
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
    }
    missing = [key for key in PID_KEYS if key not in pids]
    if missing:
        raise RuntimeError(f"Simulator omitted PIDs: {missing}")
    return {"pids": pids, "dtcs": dtcs, "pending_dtcs": []}


class DrivewaySimulator:
    def __init__(self, scenario: str = "healthy_idle", hz: float = 8.0) -> None:
        if scenario not in SCENARIOS:
            raise ValueError(f"Unknown scenario: {scenario}")
        self.scenario = scenario
        self.hz = hz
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


class ReplaySource:
    """Play a recorded telemetry session back through the simulator interface.

    ``speed`` multiplies the playback rate: 2x advances recorded time twice as
    fast as wall time, 0.5x half as fast. ``start_s`` scrubs to a recorded
    timestamp (seconds from the start of the recording). Playback loops back to
    ``start_s`` when it reaches the end of the recording.
    """

    VALID_SPEEDS = (0.5, 1.0, 2.0)

    def __init__(
        self,
        recording_id: int | None = None,
        speed: float = 1.0,
        start_s: float = 0.0,
        hz: float = 8.0,
        samples: list[dict] | None = None,
    ) -> None:
        speed = float(speed)
        if speed <= 0:
            raise ValueError("Playback speed must be greater than zero")
        self.recording_id = int(recording_id) if recording_id is not None else None
        if samples is None:
            if self.recording_id is None:
                raise ValueError("A recording id or recorded samples are required")
            from app.services.extensions import telemetry_recording

            samples = telemetry_recording.load_samples(self.recording_id)
        self.samples = sorted(
            (
                {
                    "t": float(item["t"]),
                    "pids": dict(item.get("pids") or {}),
                    "dtcs": list(item.get("dtcs") or []),
                }
                for item in samples
            ),
            key=lambda item: item["t"],
        )
        if not self.samples:
            raise ValueError("The recording has no samples to play")
        self.start_time = self.samples[0]["t"]
        self.end_time = self.samples[-1]["t"]
        self.speed = speed
        self.hz = float(hz) if hz and hz > 0 else 8.0
        self.start_s = max(self.start_time, min(self.end_time, float(start_s)))
        self.t = self.start_s
        self.scenario: str | None = None
        self.dtcs_cleared = False
        self._index = self.index_for(self.t)
        self.ticks = 0

    @property
    def span(self) -> float:
        return max(0.0, self.end_time - self.start_time)

    @property
    def duration(self) -> float:
        return self.span

    def index_for(self, t: float) -> int:
        """Index of the newest sample at or before ``t``."""
        low, high = 0, len(self.samples) - 1
        while low < high:
            middle = (low + high + 1) // 2
            if self.samples[middle]["t"] <= t:
                low = middle
            else:
                high = middle - 1
        return low

    def seek(self, t: float) -> None:
        """Scrub to a recorded time in seconds from the recording start."""
        self.t = max(self.start_time, min(self.end_time, float(t)))
        self._index = self.index_for(self.t)

    def set_speed(self, speed: float) -> None:
        if float(speed) <= 0:
            raise ValueError("Playback speed must be greater than zero")
        self.speed = float(speed)

    def clear_faults(self) -> None:
        self.dtcs_cleared = True

    def set_scenario(self, scenario: str) -> None:
        raise RuntimeError("Replay mode has no scenarios")

    def tick(self) -> dict:
        if self.t > self.end_time:
            self.t = self.start_s
        sample = self.samples[self.index_for(self.t)]
        self.t += self.speed / self.hz
        self.ticks += 1
        dtcs = [] if self.dtcs_cleared else list(sample["dtcs"])
        return {"pids": dict(sample["pids"]), "dtcs": dtcs, "pending_dtcs": []}
