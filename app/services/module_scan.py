"""One honest module scan for the Diagnose screen.

The provider answers; this module only shapes the result. A module that did not
answer keeps its own state, so nothing here can turn silence into "no faults".
"""

from __future__ import annotations

from app import db
from app.services.providers import ProviderUnavailable, ReadOnlyViolation, Request, status
from app.services.providers.registry import provider_for

READ_ONLY_NOTE = (
    "Read-only: T.I.M. reads codes, readiness and live values. It cannot clear "
    "codes, run tests or write to any module."
)


def _empty(provider: dict) -> dict:
    return {
        "provider": provider,
        "generated_at": None,
        "summary": {"modules": 0, "answered": 0, "refused": 0, "timeout": 0,
                    "not_queried": 0, "faults_reported": 0, "faults_unknown": 0},
        "modules": [],
        "notes": [READ_ONLY_NOTE],
    }


def summarise(modules: list[dict]) -> dict:
    counts = {"modules": len(modules), "answered": 0, "refused": 0, "timeout": 0,
              "not_queried": 0, "faults_reported": 0, "faults_unknown": 0}
    for module in modules:
        state = module.get("state")
        if state in {"answered", "refused", "timeout"}:
            counts[state] += 1
        else:
            counts["not_queried"] += 1
        codes = module.get("dtcs") or {}
        total = sum(len(codes.get(part) or []) for part in ("stored", "pending", "permanent"))
        if state == "answered":
            counts["faults_reported"] += total
        else:
            # The codes for this module were not read. That is not zero faults.
            counts["faults_unknown"] += 1
    return counts


def scan(device_id: int) -> dict:
    provider = provider_for(device_id)
    info = provider.describe().as_dict()
    try:
        modules = provider.scan(Request("scan", timeout_ms=8000))
    except (ProviderUnavailable, ReadOnlyViolation) as exc:
        payload = _empty({**info, "state": "failed", "reason": str(exc)})
        payload["notes"].append("The scan did not run. No results were stored.")
        db.add_module_scan(device_id, info.get("id") or "unknown", payload)
        return payload
    payload = {
        "provider": info,
        "generated_at": db.now(),
        "summary": summarise(modules),
        "modules": modules,
        "notes": [
            READ_ONLY_NOTE,
            "Every result says which provider answered it: the generic OBD-II "
            "provider or the Honda-enhanced provider.",
        ],
    }
    if info.get("source") != "honda-enhanced":
        payload["notes"].append(
            "Honda-enhanced modules are not queried: no Honda provider is installed "
            "or verified on this vehicle."
        )
    db.add_module_scan(device_id, info.get("id") or "unknown", payload)
    return payload


def latest(device_id: int) -> dict:
    stored = db.latest_module_scan(device_id)
    provider = status(device_id)
    if stored:
        payload = dict(stored["payload"])
        payload["provider"] = provider["active"]
        payload["honda"] = provider["honda"]
        payload["scanned_at"] = stored["created_at"]
        return payload
    payload = _empty(provider["active"])
    payload["honda"] = provider["honda"]
    payload["notes"].append("No scan has run for this vehicle yet.")
    return payload
