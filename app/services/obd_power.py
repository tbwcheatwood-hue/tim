"""Telemetry and Interface Module (T.I.M.) — parked low-voltage pause.

An ELM327 measures the supply at the diagnostic socket. That reading is useful
as a rough state of charge, but it is not a battery health measurement and it
is not calibrated: the datasheet quotes about 2 % and 0.1 V resolution. So this
module only ever does one thing: while the vehicle sits parked it pauses
polling when the adapter voltage stays low, and resumes once it recovers with a
hysteresis gap. It never claims the battery is protected.

The thresholds are overridable from the environment so a shop can tune them for
its own adapters.
"""

from __future__ import annotations

import os
import time

VOLTAGE_LOW_V = float(os.environ.get("TIM_PARK_VOLTAGE_LOW", "12.0"))
VOLTAGE_HYSTERESIS_V = float(os.environ.get("TIM_PARK_VOLTAGE_HYSTERESIS", "0.4"))
SUSTAIN_S = float(os.environ.get("TIM_PARK_SUSTAIN_S", "20"))
RECOVER_S = float(os.environ.get("TIM_PARK_RECOVER_S", "5"))
PARKED_RPM = float(os.environ.get("TIM_PARK_RPM", "300"))

DEFAULTS = {
    "low_v": VOLTAGE_LOW_V,
    "hysteresis_v": VOLTAGE_HYSTERESIS_V,
    "sustain_s": SUSTAIN_S,
    "recover_s": RECOVER_S,
    "parked_rpm": PARKED_RPM,
}

LOW_REASON = (
    "Parked and the adapter voltage stayed low. Polling is paused to slow the "
    "drain. This is not battery protection and not a battery test."
)
UNKNOWN_REASON = "Voltage unavailable. Polling continues at the normal rate."


def evaluate(
    voltage: float | None,
    rpm: float | None,
    sitting: float,
    paused: bool,
    cfg: dict | None = None,
) -> dict:
    """Decides the parked pause state from one sustained reading.

    ``sitting`` is how long, in seconds, the current condition (low while not
    paused, recovered while paused) has lasted. The caller owns the timer so
    this function stays pure and easy to test.
    """
    limits = dict(DEFAULTS)
    if cfg:
        limits.update(cfg)

    parked = rpm is None or float(rpm) < limits["parked_rpm"]
    if voltage is None:
        return {"paused": False, "state": "unknown", "reason": UNKNOWN_REASON, "parked": parked}
    volts = float(voltage)

    if not parked:
        return {"paused": False, "state": "ok", "reason": "Engine running: polling continues.", "parked": False}

    if not paused:
        if volts < limits["low_v"] and sitting >= limits["sustain_s"]:
            return {"paused": True, "state": "low", "reason": LOW_REASON, "parked": True}
        return {
            "paused": False,
            "state": "ok",
            "reason": f"Parked at {volts:.1f} V. Polling continues.",
            "parked": True,
        }

    if volts >= limits["low_v"] + limits["hysteresis_v"] and sitting >= limits["recover_s"]:
        return {
            "paused": False,
            "state": "recovered",
            "reason": f"Voltage recovered to {volts:.1f} V. Polling resumed.",
            "parked": True,
        }
    return {
        "paused": True,
        "state": "low",
        "reason": f"Still parked at {volts:.1f} V. Polling stays paused.",
        "parked": True,
    }


class PowerGate:
    """Holds the sustain timers around :func:`evaluate`."""

    def __init__(self, cfg: dict | None = None) -> None:
        self.cfg = dict(DEFAULTS)
        if cfg:
            self.cfg.update(cfg)
        self.paused = False
        self.state = "unknown"
        self.reason = UNKNOWN_REASON
        self.parked = False
        self._since: float | None = None
        self._condition: str | None = None
        self._voltage: float | None = None

    def _reset_timer(self, condition: str, now: float) -> None:
        if condition != self._condition:
            self._condition = condition
            self._since = now

    def observe(self, voltage: float | None, rpm: float | None, now: float | None = None) -> dict:
        now = time.monotonic() if now is None else float(now)
        self._voltage = voltage
        parked = rpm is None or float(rpm) < self.cfg["parked_rpm"]

        if voltage is None:
            self._reset_timer("unknown", now)
        elif not parked:
            self._reset_timer("driving", now)
        elif self.paused:
            self._reset_timer("recovering", now)
        else:
            self._reset_timer("low", now)

        sitting = 0.0 if self._since is None else max(0.0, now - self._since)
        result = evaluate(voltage, rpm, sitting, self.paused, self.cfg)
        was_paused = self.paused
        self.paused = bool(result["paused"])
        self.state = result["state"]
        self.reason = result["reason"]
        self.parked = bool(result["parked"])
        if self.paused != was_paused:
            # A flip restarts the timer for the condition that now applies.
            self._condition = None
            self._since = now
        return dict(result)

    def snapshot(self) -> dict:
        return {
            "parked": self.parked,
            "paused_by_voltage": self.paused,
            "state": self.state,
            "reason": self.reason,
            "voltage": self._voltage,
            "thresholds": {
                "low_v": self.cfg["low_v"],
                "hysteresis_v": self.cfg["hysteresis_v"],
                "sustain_s": self.cfg["sustain_s"],
                "recover_s": self.cfg["recover_s"],
            },
        }
