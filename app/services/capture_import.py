"""Import a recorded scan or drive from a Honda capture file.

The format is documented in docs/HONDA_INTEGRATION.md as ``tim-honda-capture/1``.
A file is accepted only when every field it claims can be checked: sample times
must ascend, numbers must be finite, module states must be known, and a write
operation anywhere in the file rejects the whole import.

A VIN is stored for the owner's own reference and always redacted on export.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from app import db

FORMAT = "tim-honda-capture/1"
KINDS = {"scan", "drive"}
MODULE_STATES = {"answered", "refused", "timeout", "not_queried", "unsupported"}
WRITE_WORDS = ("clear", "write", "actuate", "reset", "relearn", "flash", "program", "security")
OP_KEYS = {"op", "action", "command", "operation", "request", "service", "kind"}
MAX_SAMPLES = 20000
# A normal 1 Hz drive is not a gap. Only a jump of this size is kept as a hole.
MIN_GAP_S = 2.5


def redact_vin(vin: str | None) -> str:
    value = str(vin or "").strip().upper()
    if not value:
        return ""
    if len(value) <= 4:
        return "VIN redacted"
    return f"{value[:3]}…{value[-4:]}"


def check_keys(value: Any) -> None:
    """Refuses a capture whose keys describe a write. Values are not parsed."""
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = str(key).strip().lower()
            for word in WRITE_WORDS:
                if word in lowered:
                    raise ValueError(f"The capture has a {key!r} field; write records are not imported")
            if lowered in OP_KEYS and isinstance(item, str):
                operation = item.strip().lower()
                if any(operation.startswith(word) for word in WRITE_WORDS):
                    raise ValueError(f"The capture asks for {item!r}; write records are not imported")
            check_keys(item)
    elif isinstance(value, list):
        for item in value:
            check_keys(item)


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse(raw: bytes) -> dict:
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"The capture is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("The capture must hold a JSON object")
    check_keys(data)
    if str(data.get("format") or "") != FORMAT:
        raise ValueError(f"The capture format must be {FORMAT}")
    kind = str(data.get("kind") or "").strip().lower()
    if kind not in KINDS:
        raise ValueError("kind must be scan or drive")
    vehicle = data.get("vehicle") if isinstance(data.get("vehicle"), dict) else {}
    provider = data.get("provider") if isinstance(data.get("provider"), dict) else {}
    modules = data.get("modules") if isinstance(data.get("modules"), list) else []
    clean_modules = []
    for item in modules:
        if not isinstance(item, dict):
            raise ValueError("Every module entry must be an object")
        state = str(item.get("state") or "").strip().lower()
        if state not in MODULE_STATES:
            raise ValueError(f"Unknown module state {state!r}")
        low = json.dumps(item).lower()
        for word in WRITE_WORDS:
            if f'"{word}"' in low:
                raise ValueError(f"The capture mentions {word!r}; T.I.M. does not import write records")
        clean_modules.append(
            {
                "key": str(item.get("key") or "")[:64],
                "name": str(item.get("name") or item.get("key") or "")[:120],
                "state": state,
                "source": str(item.get("source") or provider.get("source") or "unknown")[:32],
                "dtcs": item.get("dtcs") if isinstance(item.get("dtcs"), dict) else {},
                "readiness": item.get("readiness") if isinstance(item.get("readiness"), dict) else None,
            }
        )
    samples = data.get("samples") if isinstance(data.get("samples"), list) else []
    if len(samples) > MAX_SAMPLES:
        raise ValueError(f"The capture holds more than {MAX_SAMPLES} samples")
    clean_samples = []
    last_t = None
    for item in samples:
        if not isinstance(item, dict):
            raise ValueError("Every sample must be an object")
        t = _number(item.get("t"))
        rpm = _number(item.get("rpm"))
        load = _number(item.get("load_pct"))
        if t is None or rpm is None or load is None:
            raise ValueError("Every sample needs t, rpm and load_pct")
        if last_t is not None and t < last_t:
            raise ValueError("Sample times must ascend; the file is out of order")
        last_t = t
        signals = {}
        raw_signals = item.get("signals") if isinstance(item.get("signals"), dict) else {}
        for key, value in raw_signals.items():
            number = _number(value)
            if number is not None:
                signals[str(key)[:48]] = number
        clean_samples.append({"t": round(t, 3), "rpm": rpm, "load_pct": load, "signals": signals})
    gaps = []
    for pair in data.get("gaps") or []:
        if isinstance(pair, list) and len(pair) == 2:
            start, end = _number(pair[0]), _number(pair[1])
            if start is not None and end is not None and end >= start:
                gaps.append([start, end])
    clean = {
        "format": FORMAT,
        "kind": kind,
        "created_at": str(data.get("created_at") or "")[:40] or None,
        "vehicle": {
            "vin": redact_vin(vehicle.get("vin")),
            "vin_redacted": bool(vehicle.get("vin")),
            "year": vehicle.get("year"),
            "make": str(vehicle.get("make") or "")[:40],
            "model": str(vehicle.get("model") or "")[:60],
        },
        "provider": {
            "id": str(provider.get("id") or "unknown")[:64],
            "version": str(provider.get("version") or "")[:40],
            "source": str(provider.get("source") or "unknown")[:32],
        },
        "modules": clean_modules,
        "samples": clean_samples,
        "gaps": gaps,
    }
    if kind == "drive" and not clean_samples:
        raise ValueError("A drive capture needs at least one sample")
    if kind == "scan" and not clean_modules:
        raise ValueError("A scan capture needs at least one module")
    return clean


def _normalise_vin(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def capture_vin(raw: bytes) -> str:
    """The VIN a file claims, before any redaction is applied."""
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    vehicle = data.get("vehicle") if isinstance(data, dict) else None
    if not isinstance(vehicle, dict):
        return ""
    return _normalise_vin(vehicle.get("vin"))


def vin_check(device_id: int, raw: bytes) -> dict:
    """Compare the capture VIN with the profile before the file is stored.

    A clear mismatch is refused: a CR-V drive must never land in the HR-V map.
    A profile with no VIN is not proof either, so the panel asks the owner.
    """
    profile = db.get_vehicle(device_id) or {}
    profile_vin = _normalise_vin(profile.get("vin"))
    found = capture_vin(raw)
    if not found:
        state = "no-capture-vin"
    elif not profile_vin:
        state = "no-profile-vin"
    elif found == profile_vin:
        state = "match"
    else:
        state = "mismatch"
    return {
        "state": state,
        "profile_vin": redact_vin(profile_vin) or None,
        "capture_vin": redact_vin(found) or None,
    }


def store(device_id: int, filename: str, raw: bytes, label: str = "", note: str = "") -> dict:
    capture = parse(raw)
    return db.add_capture(
        device_id,
        capture["kind"],
        filename[:120],
        capture,
        len(capture["samples"]),
        source_sha=hashlib.sha256(raw).hexdigest(),
        label=label,
        note=note,
    )


def replay_session_for(device_id: int, capture_id: int) -> int:
    """Turn a capture into a throwaway session so replay can stream it.

    The session is marked source_mode 'capture' and is never listed as a
    recording; it exists only so the replay loop has samples to walk.
    """
    row = db.get_capture(capture_id)
    if not row or int(row["device_id"]) != int(device_id):
        raise KeyError("Capture not found for this vehicle")
    for session in db.list_sessions(device_id):
        if session.get("source_mode") != "capture":
            continue
        if int((session.get("summary") or {}).get("capture_id") or 0) == int(capture_id):
            return int(session["id"])
    summary = {"source": "capture", "capture_id": capture_id}
    samples: list[tuple[float, str, float | None]] = []
    for sample in row["payload"]["samples"]:
        t = float(sample["t"])
        samples.append((t, "rpm", float(sample["rpm"])))
        samples.append((t, "load_pct", float(sample["load_pct"])))
        for key, value in (sample.get("signals") or {}).items():
            samples.append((t, str(key)[:48], float(value)))
    if not samples:
        raise ValueError("That capture holds no samples to replay")
    session_id = db.create_session(device_id, "capture", summary, f"Replay of {row['filename']}")
    db.add_telemetry_samples(session_id, samples)
    db.end_session(session_id, summary)
    return session_id


def detail(capture_id: int) -> dict:
    row = db.get_capture(capture_id)
    if not row:
        raise KeyError("Capture not found")
    payload = row["payload"]
    samples = payload["samples"]
    gaps = list(payload.get("gaps") or [])
    # A recorded time jump is a gap, not a straight line between two samples.
    for before, after in zip(samples, samples[1:]):
        if after["t"] - before["t"] >= MIN_GAP_S:
            pair = [before["t"], after["t"]]
            if pair not in gaps:
                gaps.append(pair)
    return {
        "capture": {
            "id": row["id"],
            "device_id": row["device_id"],
            "kind": row["kind"],
            "filename": row["filename"],
            "samples": row["rows"],
            "created_at": row["created_at"],
            "provider": payload["provider"],
            "vehicle": payload["vehicle"],
            "modules": payload["modules"],
        },
        "timeline": samples,
        "gaps": gaps,
        "duration_s": round(samples[-1]["t"] - samples[0]["t"], 3) if samples else 0.0,
    }


def _means(capture: dict) -> dict:
    values: dict[str, list[float]] = {}
    for sample in capture.get("samples") or []:
        for key, value in (sample.get("signals") or {}).items():
            values.setdefault(key, []).append(value)
        values.setdefault("rpm", []).append(sample["rpm"])
        values.setdefault("load_pct", []).append(sample["load_pct"])
    return {key: sum(items) / len(items) for key, items in values.items() if items}


def compare(device_id: int, capture_id: int, baseline_id: int) -> dict:
    """Health summary against another capture from the same vehicle."""
    current = db.get_capture(capture_id)
    baseline = db.get_capture(baseline_id)
    if not current or not baseline:
        raise KeyError("Capture not found")
    if current["device_id"] != device_id or baseline["device_id"] != device_id:
        raise ValueError("Both captures must belong to this vehicle")
    now, before = _means(current["payload"]), _means(baseline["payload"])
    rows = []
    for key in sorted(set(now) & set(before)):
        delta = now[key] - before[key]
        rows.append(
            {
                "signal": key,
                "baseline": round(before[key], 2),
                "current": round(now[key], 2),
                "delta": round(delta, 2),
                "delta_pct": round(delta / abs(before[key]) * 100.0, 1) if before[key] else None,
            }
        )

    def codes(capture: dict) -> set[str]:
        found = set()
        for module in capture["payload"].get("modules") or []:
            for part in ("stored", "pending", "permanent"):
                for code in (module.get("dtcs") or {}).get(part) or []:
                    if isinstance(code, dict) and code.get("code"):
                        found.add(str(code["code"]))
        return found

    return {
        "device_id": device_id,
        "capture": capture_id,
        "baseline": baseline_id,
        "signals": rows,
        "codes_added": sorted(codes(current) - codes(baseline)),
        "codes_gone": sorted(codes(baseline) - codes(current)),
        "note": (
            "A mean difference is a measurement, not a diagnosis. It only "
            "compares these two recordings from this vehicle."
        ),
    }


def redacted_payload(payload: dict) -> dict:
    """A copy of a capture document with its VIN replaced. One rule, one place."""
    document = json.loads(json.dumps(payload))
    vehicle = dict(document.get("vehicle") or {})
    vehicle["vin"] = "VIN redacted"
    vehicle["vin_redacted"] = True
    document["vehicle"] = vehicle
    return document


def export(capture_id: int) -> dict:
    row = db.get_capture(capture_id)
    if not row:
        raise KeyError("Capture not found")
    payload = redacted_payload(row["payload"])
    payload["exported_by"] = "T.I.M."
    return {"filename": f"capture-{capture_id}.json", "document": payload}
