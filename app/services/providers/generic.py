"""The built-in generic OBD-II provider.

It reads what a complaint adapter can actually give: the engine computer over
the emissions protocol, plus the VIN the ECU reports. Every other Honda module
is listed as *not queried* with the reason, never as clean.
"""

from __future__ import annotations

import time

from app.services.dtc_dictionary import get_dtc
from app.services.extensions.obd import manager
from app.services.providers.contract import (
    ProviderInfo,
    ProviderUnavailable,
    Request,
    guard,
)

MODULE_NAMES = (
    ("pcm", "Engine (PCM / PGM-FI)"),
    ("transmission", "Transmission (CVT / AT)"),
    ("abs_vsa", "ABS / VSA"),
    ("srs", "SRS airbags"),
    ("eps", "Power steering (EPS)"),
    ("tpms", "Tyre pressure (TPMS)"),
    ("cluster", "Instrument cluster"),
    ("gateway", "Gateway"),
)

NOT_ADDRESSABLE = (
    "Generic OBD-II cannot address this module. A Honda-enhanced provider is "
    "needed, and it must be installed and verified on this vehicle first."
)


def _codes(items: list, status: str) -> list[dict]:
    out = []
    for item in items or []:
        code = item.get("code") if isinstance(item, dict) else str(item)
        if not code:
            continue
        info = get_dtc(code) or {}
        out.append(
            {
                "code": code,
                "description": info.get("description") or "No description in the local code list",
                "status": status,
            }
        )
    return out


class GenericOBDProvider:
    """Reads the live session T.I.M. already owns. Never starts one itself."""

    def __init__(self, device_id: int) -> None:
        self.device_id = int(device_id)
        self.info = ProviderInfo(
            id="generic-obd",
            label="Generic OBD-II",
            source="generic-obd",
            version="built-in",
            transports=["elm327", "serial", "rfcomm", "tcp"],
            state="ready",
        )
        self._cancelled = False

    def describe(self) -> ProviderInfo:
        return self.info

    def cancel(self) -> None:
        self._cancelled = True

    def close(self) -> None:
        self._cancelled = True

    def scan(self, request: Request) -> list[dict]:
        guard(request.op)
        self._cancelled = False
        session = manager.get(self.device_id)
        modules: list[dict] = []
        started = time.monotonic()
        if session is None or not session.running:
            modules.append(
                {
                    "key": "pcm",
                    "name": MODULE_NAMES[0][1],
                    "state": "not_queried",
                    "source": "generic-obd",
                    "detail": "No telemetry session is open, so nothing was asked.",
                    "latency_ms": None,
                    "dtcs": {"stored": [], "pending": [], "permanent": []},
                    "readiness": None,
                    "freeze": None,
                }
            )
            for key, name in MODULE_NAMES[1:]:
                modules.append(self._silent(key, name))
            return modules

        source = session.diagnostics_source() or {}
        codes = source.get("codes") or {}
        stored = _codes(codes.get("stored"), "stored")
        pending = _codes(codes.get("pending"), "pending")
        permanent = _codes(codes.get("permanent"), "permanent")
        supported = bool(source.get("supported_pids"))
        connected = bool(source.get("connected"))
        if connected and supported:
            state, detail = "answered", "Answered the generic OBD-II requests."
        elif connected:
            state, detail = "refused", "The engine computer answered the link but refused the OBD-II request list."
        else:
            state, detail = "timeout", "The adapter did not answer within the session timeout."
        readiness = source.get("readiness") or None
        monitors = []
        if isinstance(readiness, dict):
            for name, status in (readiness.get("monitors") or {}).items():
                monitors.append({"name": name, "status": "ready" if status else "not ready"})
        modules.append(
            {
                "key": "pcm",
                "name": MODULE_NAMES[0][1],
                "state": state,
                "source": "generic-obd",
                "detail": detail,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "dtcs": {"stored": stored, "pending": pending, "permanent": permanent},
                "readiness": (
                    {"ready": all(m["status"] == "ready" for m in monitors), "monitors": monitors}
                    if monitors
                    else None
                ),
                "freeze": None,
            }
        )
        for key, name in MODULE_NAMES[1:]:
            modules.append(self._silent(key, name))
        return modules

    def _silent(self, key: str, name: str) -> dict:
        return {
            "key": key,
            "name": name,
            "state": "not_queried",
            "source": "generic-obd",
            "detail": NOT_ADDRESSABLE,
            "latency_ms": None,
            "dtcs": {"stored": [], "pending": [], "permanent": []},
            "readiness": None,
            "freeze": None,
        }

    def read(self, request: Request) -> dict:
        guard(request.op)
        if request.op == "describe":
            return self.info.as_dict()
        session = manager.get(self.device_id)
        if session is None or not session.running:
            raise ProviderUnavailable("No telemetry session is open for this vehicle.")
        if request.op == "read_dtcs":
            source = session.diagnostics_source() or {}
            codes = source.get("codes") or {}
            return {
                "stored": _codes(codes.get("stored"), "stored"),
                "pending": _codes(codes.get("pending"), "pending"),
                "permanent": _codes(codes.get("permanent"), "permanent"),
            }
        if request.op == "read_readiness":
            return (session.diagnostics_source() or {}).get("readiness") or {}
        if request.op == "read_live":
            latest = session.latest or {}
            return {"pids": latest.get("pids") or {}, "dtcs": latest.get("dtcs") or []}
        if request.op == "read_vin":
            latest = session.latest or {}
            vin = str(latest.get("vin") or "").strip().upper()
            if not vin:
                raise ProviderUnavailable(
                    "The adapter has not reported a VIN for this session, so no VIN is shown."
                )
            return {"vin": vin, "source": "generic-obd"}
        raise ProviderUnavailable(f"Generic OBD-II does not implement {request.op}")
