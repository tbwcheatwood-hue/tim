"""Telemetry and Interface Module (T.I.M.) — one honest Diagnose payload.

The garage screen shows stored, pending and permanent codes, freeze frames,
readiness monitors and Mode 06 results together. Each section states what the
ECU actually reported and what it cannot support:

* a stored code is only called an active fault when the MIL is commanded on,
* an unsupported monitor is never "ready",
* an untrusted Mode 06 unit or scale is never turned into a pass or a near limit,
* a missing freeze frame says so instead of showing zeros.

No function predicts that a specific part will fail. The guided tree and the
assistant start from these measurements, not from a guessed repair.
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.services.diagnose_rules import (
    KNOWN_UNITS,
    SCALE_TABLE,
    RESERVED_SCALES,
    is_signed_scale,
    limit_comparison,
    monitors_for,
    near_limit,
    normalise_scale,
)
from app.services.dtc_dictionary import get_dtc

# Freeze-frame PIDs use the Mode 01 scalings (J1979 Annex B). Only the common
# generic frame signals are named; anything else keeps its raw key.
FREEZE_PID_INFO: dict[str, tuple[str, str, int]] = {
    "rpm": ("Engine speed", "rpm", 0),
    "vehicle_speed_kph": ("Vehicle speed", "km/h", 0),
    "coolant_temp_c": ("Coolant temperature", "C", 0),
    "intake_temp_c": ("Intake air temperature", "C", 0),
    "load_pct": ("Calculated load", "%", 1),
    "stft_b1": ("Short-term fuel trim bank 1", "%", 1),
    "ltft_b1": ("Long-term fuel trim bank 1", "%", 1),
    "maf_gs": ("MAF air flow", "g/s", 2),
    "map_kpa": ("Intake manifold pressure", "kPa", 0),
    "throttle_pct": ("Throttle position", "%", 1),
    "timing_advance_deg": ("Timing advance", "deg", 1),
    "o2_b1s1_v": ("O2 bank 1 sensor 1", "V", 2),
    "o2_b1s2_v": ("O2 bank 1 sensor 2", "V", 2),
    "battery_v": ("Control module voltage", "V", 2),
    "fuel_status": ("Fuel system status", "", 0),
    "misfire_count": ("Misfire count", "count", 0),
}

READINESS_DISCLAIMER = (
    "Readiness says whether the ECU's own self-tests have completed since the "
    "codes were cleared. It is not a prediction that the vehicle will pass an "
    "inspection."
)

CODES_NOTE = (
    "A stored code is a confirmed test failure the ECU recorded. It does not "
    "prove the mapped part is failing right now: test the circuit before "
    "replacing anything."
)


def _num(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _text(value) -> str:
    return str(value or "").strip()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _session_source(device_id: int) -> dict:
    """Reads the adapter's diagnostics snapshot without ever raising."""
    result: dict = {
        "kind": "none",
        "adapter": {"name": "none", "protocol": None},
        "source": {},
        "error": None,
    }
    try:
        from app.services.extensions.obd import manager

        session = manager.get(int(device_id))
    except Exception as exc:  # noqa: BLE001 -- a missing session is a normal state
        result["error"] = f"The adapter state could not be read: {exc}"
        return result
    if session is None:
        return result
    result["kind"] = "simulator" if getattr(session, "mode", None) == "simulator" else "live"
    getter = getattr(session, "diagnostics_source", None)
    if callable(getter):
        try:
            payload = getter() or {}
            if isinstance(payload, dict):
                result["source"] = payload
        except Exception as exc:  # noqa: BLE001 -- report, never 500 the screen
            result["error"] = f"The ECU data could not be read: {exc}"
    adapter = result["source"].get("adapter")
    if isinstance(adapter, dict) and adapter:
        result["adapter"] = {
            "name": _text(adapter.get("name")) or "ELM327",
            "protocol": _text(adapter.get("protocol")) or None,
        }
    elif result["kind"] == "simulator":
        result["adapter"] = {"name": "Driveway simulator", "protocol": "ISO 15765-4 (simulated)"}
    return result


def classify_codes(source: dict) -> dict:
    """Splits the ECU's code lists and labels each one from the data alone."""
    raw_mil = source.get("mil")
    # No session, or an adapter that does not report the lamp: unknown, not off.
    mil = None if raw_mil is None else bool(raw_mil)
    raw_confirmed = _num(source.get("confirmed_count"))
    # A reported 0 is a fact, not a missing value: only fall back to the stored
    # list when the ECU said nothing at all.
    confirmed_count = (
        int(raw_confirmed)
        if raw_confirmed is not None
        else len((source.get("codes") or {}).get("stored") or [])
    )
    raw = source.get("codes") or {}
    sections: dict[str, list[dict]] = {"stored": [], "pending": [], "permanent": []}

    for section in ("stored", "pending", "permanent"):
        for item in raw.get(section) or []:
            code = _text(item.get("code") if isinstance(item, dict) else item).upper()
            if not code:
                continue
            info = get_dtc(code)
            if section == "stored":
                label = "Active fault (MIL on)" if mil else "Stored (confirmed)"
                severity = "critical" if mil else "warning"
                in_mil = mil
            elif section == "pending":
                label = "Pending"
                severity = "warning"
                in_mil = False
            else:
                label = "Permanent"
                # A permanent code is not cleared by a scan tool; it is not a
                # statement that the fault is happening at this moment.
                severity = "warning"
                in_mil = False
            sections[section].append(
                {
                    "code": code,
                    "title": info["description"],
                    "summary": info["summary"],
                    "known": info["known"],
                    "subsystem": info["subsystem"],
                    "state_label": label,
                    "severity": severity,
                    "in_mil": in_mil,
                    "suspect_meshes": info["primary_meshes"] + info["secondary_meshes"],
                }
            )

    active_count = len(sections["stored"]) if mil else 0
    if mil:
        mil_note = (
            f"The ECU has commanded the malfunction lamp on with {confirmed_count} confirmed "
            "code(s). Treat the stored list as active until the tests say otherwise."
        )
    elif mil is None:
        mil_note = "The ECU did not report the malfunction lamp state, so no code is called active."
    else:
        mil_note = "The malfunction lamp is reported off. Stored codes are history, not an active command."
    return {
        "mil": mil,
        "confirmed_count": confirmed_count,
        "active_count": active_count,
        **sections,
        "note": f"{mil_note} {CODES_NOTE}",
    }


def readiness(source: dict) -> dict:
    """Ready / Not ready / Not supported, with support checked before readiness."""
    block = source.get("readiness") or {}
    ignition = _text(block.get("ignition")).lower() or None
    standard = "compression" if ignition == "compression" else "spark"
    standard_unknown = ignition not in {"spark", "compression"}
    reported = block.get("monitors") or {}

    rows: list[dict] = []
    for monitor_id, label in monitors_for(ignition):
        entry = reported.get(monitor_id) or {}
        supported = bool(entry.get("supported"))
        complete = bool(entry.get("complete"))
        if not supported:
            state = "not_supported"
        elif complete:
            state = "ready"
        else:
            state = "not_ready"
        rows.append(
            {
                "id": monitor_id,
                "label": label,
                "state": state,
                "supported": supported,
                "complete": complete,
                "reported": bool(entry),
            }
        )

    ready_count = sum(1 for row in rows if row["state"] == "ready")
    not_ready_count = sum(1 for row in rows if row["state"] == "not_ready")
    not_supported_count = sum(1 for row in rows if row["state"] == "not_supported")

    if not reported:
        summary = "The ECU did not report monitor status."
    elif not_ready_count:
        summary = f"{not_ready_count} monitor(s) have not finished running since the codes were cleared."
    elif ready_count:
        summary = "Every supported monitor has finished running since the codes were cleared."
    else:
        summary = "The ECU reported no supported monitor, so there is no readiness result to report."
    return {
        "ignition": ignition,
        "standard": standard,
        "standard_unknown": standard_unknown,
        "monitors": rows,
        "ready_count": ready_count,
        "not_ready_count": not_ready_count,
        "not_supported_count": not_supported_count,
        "summary": summary,
        "disclaimer": READINESS_DISCLAIMER,
    }


def freeze_frames(source: dict) -> list[dict]:
    """The stored Mode 02 frame, or nothing at all when the ECU has none."""
    frame = source.get("freeze_frame")
    if not isinstance(frame, dict) or not frame:
        return []
    code = _text(frame.get("code")).upper()
    pids = frame.get("pids") or {}
    values: list[dict] = []
    omitted: list[str] = []
    for key, raw in pids.items():
        number = _num(raw)
        if number is None:
            omitted.append(str(key))
            continue
        label, unit, digits = FREEZE_PID_INFO.get(key, (str(key).replace("_", " ").title(), "", 0))
        values.append(
            {
                "pid": key,
                "label": label,
                "value": round(number, digits) if digits else number,
                "unit": unit,
                "digits": digits,
            }
        )
    notes = [
        "A freeze frame is the snapshot the ECU took when it stored this code. "
        "It is not the current engine state."
    ]
    if code:
        notes.append(f"This frame belongs to {code} (Mode 02 PID 02).")
    if omitted:
        notes.append("The ECU reported no value for: " + ", ".join(sorted(omitted)) + ".")
    return [
        {
            "code": code,
            "captured_at_offset_s": _num(frame.get("captured_at_offset_s")),
            "available": bool(values),
            "values": values,
            "notes": notes,
        }
    ]


def _mode06_row(raw: dict, index: int) -> dict:
    obdmid = _text(raw.get("obdmid")).upper() or "--"
    tid = _text(raw.get("tid")).upper() or "--"
    name = _text(raw.get("name")) or f"OBDMID {obdmid} TID {tid}"
    unit = _text(raw.get("unit"))
    scale_key = normalise_scale(raw.get("scale_id"))
    value = _num(raw.get("value"))
    min_limit = _num(raw.get("min_limit"))
    max_limit = _num(raw.get("max_limit"))
    comparison = limit_comparison(value, min_limit, max_limit)

    reasons: list[str] = []
    unit_ok = unit in KNOWN_UNITS
    if not unit_ok:
        reasons.append("unit is not a recognised engineering unit")
    scale_ok = scale_key is not None and scale_key not in RESERVED_SCALES and scale_key in SCALE_TABLE
    if not scale_ok:
        reasons.append("scaling id is reserved or not decoded by T.I.M.")
    if value is not None and value < 0 and scale_key is not None and not is_signed_scale(scale_key):
        reasons.append("a negative value was reported with an unsigned scaling id")
        scale_ok = False
    largest = max(abs(min_limit or 0.0), abs(max_limit or 0.0))
    if value is not None and largest > 0 and abs(value) > largest * 10:
        reasons.append("the value is far outside the reported limits, so the scaling is suspect")
        scale_ok = False

    trustworthy = unit_ok and scale_ok
    if not trustworthy:
        result = "unknown"
    elif comparison == "incomplete":
        result = "incomplete"
    else:
        result = comparison

    near = bool(trustworthy and result == "pass" and near_limit(value, min_limit, max_limit))
    if result == "incomplete" and min_limit in (None, 0.0) and max_limit in (None, 0.0):
        note = "The ECU reported value and limits as zero: the monitor has not produced a result."
    elif result == "incomplete":
        # A missing value or a missing limit must never read as "inside the limit".
        note = (
            "The ECU did not report a usable value and limit for this test, so it is "
            "neither a pass nor a fail."
        )
    elif not trustworthy:
        note = "Decoded value is not trustworthy: " + "; ".join(reasons) + "."
    elif near:
        note = "Passing, but within 2% of a reported limit. Watch it on the next drive."
    elif result == "fail":
        note = "The reported value is outside the ECU's own limit for this test."
    else:
        note = "The reported value is inside the ECU's limit."
    if unit and not unit_ok:
        unit = "raw/unknown"
    return {
        "index": index,
        "obdmid": obdmid,
        "tid": tid,
        "name": name,
        "unit": unit or "raw/unknown",
        "scale_id": scale_key,
        "value": value,
        "min_limit": min_limit,
        "max_limit": max_limit,
        "result": result,
        "near_limit": near,
        "trustworthy": trustworthy,
        "note": note,
    }


def mode06(source: dict) -> list[dict]:
    """Mode 06 rows with the ECU's own limits; unknown decodings stay unknown."""
    rows = source.get("mode06")
    if not isinstance(rows, list):
        return []
    out: list[dict] = []
    for index, raw in enumerate(rows):
        if not isinstance(raw, dict):
            continue
        out.append(_mode06_row(raw, index))
    return out


def diagnostics_payload(device_id: int) -> dict:
    """The whole Diagnose workspace for one vehicle, safe on every failure."""
    context = _session_source(device_id)
    source = context["source"]
    codes = classify_codes(source)
    monitors = readiness(source)
    frames = freeze_frames(source)
    tests = mode06(source)

    limitations: list[str] = []
    if context["error"]:
        limitations.append(context["error"])
    if context["kind"] == "none":
        limitations.append(
            "No adapter session is running, so there are no ECU codes, readiness monitors "
            "or Mode 06 results to show."
        )
    if context["kind"] == "simulator":
        limitations.append(
            "Source is T.I.M.'s labelled driveway simulator, not a connected vehicle."
        )
    if context["kind"] == "live":
        limitations.append(
            "Mode 06 and freeze-frame support differ per ECU and protocol; rows the adapter "
            "cannot read are shown as missing, not as failures."
        )
    if monitors["standard_unknown"] and monitors["monitors"]:
        limitations.append(
            "The ECU did not report its ignition type, so the monitor labels use the spark-ignition order."
        )
    if code_count(codes) and not frames:
        limitations.append("The ECU reported no freeze frame for the stored code(s).")
    untrusted = sum(1 for row in tests if not row["trustworthy"])
    if untrusted:
        limitations.append(
            f"{untrusted} Mode 06 row(s) could not be decoded to a known unit and scale and are "
            "shown without a pass or fail."
        )
    if not tests:
        limitations.append("The ECU reported no Mode 06 test results.")

    return {
        "device_id": int(device_id),
        "source": {
            "kind": context["kind"],
            "adapter": context["adapter"],
            "captured_at": _now_iso(),
        },
        "mil": codes["mil"],
        "codes": codes,
        "readiness": monitors,
        "freeze_frames": frames,
        "mode06": tests,
        "limitations": limitations,
        "counts": {
            "stored": len(codes["stored"]),
            "pending": len(codes["pending"]),
            "permanent": len(codes["permanent"]),
            "active": codes["active_count"],
            "monitors_not_ready": monitors["not_ready_count"],
            "monitors_not_supported": monitors["not_supported_count"],
            "mode06": len(tests),
            "mode06_untrusted": untrusted,
        },
    }


def code_count(codes: dict) -> int:
    return len(codes.get("stored") or []) + len(codes.get("pending") or []) + len(codes.get("permanent") or [])
