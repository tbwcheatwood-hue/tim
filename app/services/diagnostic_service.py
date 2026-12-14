"""Telemetry and Interface Module (T.I.M.) — snapshot diagnosis and DTC scene commands."""

from __future__ import annotations

from app import db
from app.services.ai_manager import SHOP_FLOOR_PROMPT, ask
from app.services.dtc_dictionary import get_dtc, meshes_for
from app.services.query_service import search
from app.services.vehicle import profile_text


def _avg(samples: list[dict], key: str, pred=None) -> float | None:
    vals = []
    for sample in samples:
        pids = sample.get("pids") or {}
        if pids.get(key) is None:
            continue
        if pred and not pred(pids):
            continue
        vals.append(float(pids[key]))
    if not vals:
        return None
    return sum(vals) / len(vals)


def _fmt(value: float | None, suffix: str, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    if signed:
        return f"{value:+.1f}{suffix}"
    return f"{value:.1f}{suffix}"


def scene_for_dtcs(dtcs: list[str], pids: dict | None = None) -> dict:
    pids = pids or {}
    meshes = meshes_for(dtcs)
    highlights = []
    for mesh in meshes["primary"]:
        highlights.append({"mesh": mesh, "role": "primary", "color": "#e53935", "tag": _tag(dtcs, pids)})
    for mesh in meshes["secondary"]:
        highlights.append({"mesh": mesh, "role": "secondary", "color": "#ffb300", "tag": ", ".join(dtcs)})
    focus = meshes["primary"][0] if meshes["primary"] else None
    return {
        "type": "scene_command",
        "explode": 0.55 if dtcs else 0.0,
        "view": None,
        "isolate": None,
        "focus": focus,
        "torque_sequence": False,
        "highlight": highlights,
        "dtcs": list(dtcs),
    }


def _tag(dtcs: list[str], pids: dict) -> str:
    codes = set(dtcs)
    if "P0171" in codes or "P0174" in codes:
        return f"STFT {_fmt(pids.get('stft_b1'), '%', True)}  LTFT {_fmt(pids.get('ltft_b1'), '%', True)}"
    if codes.intersection({"P0300", "P0301", "P0302", "P0303", "P0304"}):
        return f"RPM {_fmt(pids.get('rpm'), '')}"
    if codes.intersection({"P0128", "P0217", "P0125"}):
        return f"Coolant {_fmt(pids.get('coolant_temp_c'), ' C')}"
    if codes.intersection({"P0133", "P0134", "P0135"}):
        return f"O2 {_fmt(pids.get('o2_b1s1_v'), ' V')}"
    return ", ".join(dtcs)


def _cause(title: str, confidence: float, detail: str, meshes: list[str], tests: list[str]) -> dict:
    return {
        "title": title,
        "confidence": round(max(0.05, min(0.97, confidence)), 2),
        "detail": detail,
        "suspect_meshes": meshes,
        "verification_tests": tests,
    }


def _trim_drop(samples: list[dict]) -> float | None:
    low = _avg(samples, "stft_b1", lambda p: (p.get("load_pct") or 0) < 20)
    high = _avg(samples, "stft_b1", lambda p: (p.get("load_pct") or 0) > 50)
    if low is None or high is None:
        return None
    return low - high


def analyze(samples: list[dict], dtcs: list[str]) -> list[dict]:
    stft = _avg(samples, "stft_b1")
    ltft = _avg(samples, "ltft_b1")
    coolant = _avg(samples, "coolant_temp_c")
    rpm_min = None
    rpm_avg = _avg(samples, "rpm")
    rpms = [float(s["pids"]["rpm"]) for s in samples if s.get("pids", {}).get("rpm") is not None]
    if rpms:
        rpm_min = min(rpms)
    o2_vals = [float(s["pids"]["o2_b1s1_v"]) for s in samples if s.get("pids", {}).get("o2_b1s1_v") is not None]
    causes: list[dict] = []
    codes = {code.upper() for code in dtcs}

    lean = "P0171" in codes or "P0174" in codes or ((stft or 0) > 12 and (ltft or 0) > 10)
    if lean:
        confidence = 0.58
        if stft and stft > 15:
            confidence += 0.18
        if ltft and ltft > 12:
            confidence += 0.1
        drop = _trim_drop(samples)
        if drop is not None and drop > 6:
            confidence += 0.08
        causes.append(
            _cause(
                "Unmetered air on bank 1",
                confidence,
                f"Short-term trim is {_fmt(stft, '%', True)} and long-term trim is {_fmt(ltft, '%', True)}. "
                "Trims this high at idle that fall under load point at a vacuum leak or a tired intake boot ahead of the MAF.",
                ["maf_sensor", "intake_manifold", "vacuum_lines", "fuel_injectors", "o2_b1s1"],
                [
                    "Vacuum test: spray a small propane or carb-cleaner puff around the intake boot and manifold gasket while watching STFT fall.",
                    "Smoke-test the intake tract with the engine off.",
                    "Multimeter the MAF signal wire at idle and at a snap throttle; compare grams/sec with RPM.",
                ],
            )
        )
    if "P0303" in codes or (rpm_avg and rpm_min is not None and rpm_avg - rpm_min > 70 and "P0303" in codes):
        causes.append(
            _cause(
                "Cylinder 3 misfire",
                0.84,
                f"RPM is dipping to {_fmt(rpm_min, '')} against an average of {_fmt(rpm_avg, '')}, with timing pulled back. "
                "The pattern is a single-cylinder mechanical or ignition miss on cylinder 3.",
                ["injector_3", "spark_plug_3", "coil_pack", "piston_3"],
                [
                    "Swap the cylinder 3 coil with cylinder 1 and see whether the misfire code moves.",
                    "Multimeter the cylinder 3 injector resistance and compare it with the others.",
                    "Compression test cylinder 3, then a leak-down if it is low.",
                ],
            )
        )
    hot = "P0128" in codes or "P0217" in codes or (coolant is not None and coolant >= 108)
    if hot:
        note = (
            "SAE P0128 normally means the engine is too cold. Live coolant is high, so treat this as a stuck-closed thermostat, "
            "a weak water pump, or restricted radiator airflow."
        )
        causes.append(
            _cause(
                "Cooling system not rejecting heat",
                0.8 if coolant and coolant >= 108 else 0.62,
                f"Coolant temperature is {_fmt(coolant, ' C')}. {note}",
                ["thermostat", "water_pump", "engine_block", "coolant_temp_sensor"],
                [
                    "Infrared the upper and lower radiator hoses. A closed thermostat stays hot on the engine side and cool on the radiator side.",
                    "Confirm coolant level and that the water-pump weep hole is dry.",
                    "Multimeter the coolant-temperature sensor against a known-good resistance chart.",
                ],
            )
        )
    if "P0133" in codes or "P0134" in codes:
        span = (max(o2_vals) - min(o2_vals)) if len(o2_vals) > 2 else None
        causes.append(
            _cause(
                "Lazy upstream oxygen sensor",
                0.83 if span is not None and span < 0.45 else 0.7,
                f"Bank 1 Sensor 1 is not switching cleanly"
                + (f" (span {span:.2f} V)." if span is not None else ".")
                + " Fuel trims wander because the feedback loop is late.",
                ["o2_b1s1", "exhaust_manifold"],
                [
                    "Multimeter the sensor heater circuit for power and ground with the key on.",
                    "Scope the signal and count switches at 2500 rpm. A good sensor crosses 0.45 V several times a second.",
                    "Check for an exhaust leak ahead of the sensor before replacing it.",
                ],
            )
        )
    for code in sorted(codes):
        if any(code in cause["detail"] or code in cause["title"] for cause in causes):
            continue
        if code in {"P0171", "P0303", "P0128", "P0133", "P0217", "P0134"}:
            continue
        info = get_dtc(code)
        if not info["known"] and not info["primary_meshes"]:
            continue
        causes.append(
            _cause(
                info["description"],
                0.55,
                info["summary"],
                info["primary_meshes"] + info["secondary_meshes"],
                ["Confirm the code is active, record freeze frame, then test the mapped circuit before replacing parts."],
            )
        )
    if not causes:
        causes.append(
            _cause(
                "No active fault pattern",
                0.9,
                f"Trims are {_fmt(stft, '%', True)} / {_fmt(ltft, '%', True)}, coolant is {_fmt(coolant, ' C')}, "
                f"and no active DTC is set. Leave the assembly together.",
                [],
                ["Record a 30 second idle snapshot before any teardown."],
            )
        )
    causes.sort(key=lambda item: item["confidence"], reverse=True)
    for index, cause in enumerate(causes, start=1):
        cause["rank"] = index
    return causes


def build_llm_prompt(device: dict, vehicle: dict | None, samples: list[dict], dtcs: list[str], chunks: list[dict], causes: list[dict]) -> str:
    latest = samples[-1]["pids"] if samples else {}
    definitions = []
    for code in dtcs:
        info = get_dtc(code)
        definitions.append(f"{info['code']}: {info['description']}. {info['summary']}")
    chunk_text = "\n".join(
        f"Manual page {chunk['page_num']}: {chunk['text'][:420]}" for chunk in chunks[:4]
    ) or "No manual chunks matched."
    cause_text = "\n".join(
        f"{c['rank']}. {c['title']} ({int(c['confidence']*100)}%) meshes {', '.join(c['suspect_meshes']) or 'none'}"
        for c in causes
    )
    pid_line = ", ".join(f"{key}={value}" for key, value in latest.items())
    return (
        f"{SHOP_FLOOR_PROMPT}\n"
        f"Equipment: {profile_text(vehicle, device)}\n"
        f"Active DTCs: {', '.join(dtcs) or 'none'}\n"
        f"Definitions:\n" + ("\n".join(definitions) or "none") + "\n"
        f"Latest PIDs: {pid_line or 'none'}\n"
        f"Ring samples: {len(samples)}\n"
        f"Ranked causes already computed:\n{cause_text}\n"
        f"Manual excerpts:\n{chunk_text}\n"
        "Write a short shop-floor note. Lead with the number, the unit, and the next test."
    )


def render_markdown(summary: str, causes: list[dict], narrative: str | None) -> str:
    lines = ["# T.I.M. diagnosis", "", summary, ""]
    for cause in causes:
        lines.append(f"## {cause['rank']}. {cause['title']} ({int(cause['confidence'] * 100)}%)")
        lines.append(cause["detail"])
        if cause["suspect_meshes"]:
            lines.append("Suspect meshes: " + ", ".join(cause["suspect_meshes"]))
        lines.append("Next tests:")
        for test in cause["verification_tests"]:
            lines.append(f"- {test}")
        lines.append("")
    if narrative:
        lines.append(narrative.strip())
    return "\n".join(lines).strip()


def diagnose(device_id: int, samples: list[dict], dtcs: list[str], trigger_reason: str, session_id: int | None) -> dict:
    device = db.get_device(device_id) or {"id": device_id, "name": "device"}
    vehicle = db.get_vehicle(device_id)
    causes = analyze(samples, dtcs)
    query = " ".join(dtcs) or "idle baseline"
    if causes and causes[0]["suspect_meshes"]:
        query += " " + " ".join(causes[0]["suspect_meshes"])
    chunks = search(device_id, query, limit=4)
    prompt = build_llm_prompt(device, vehicle, samples, dtcs, chunks, causes)
    narrative = ask("Give the shop-floor diagnosis.", prompt)
    latest = samples[-1]["pids"] if samples else {}
    if dtcs:
        summary = f"Active {', '.join(dtcs)}. " + causes[0]["detail"]
    else:
        summary = causes[0]["detail"]
    markdown = render_markdown(summary, causes, narrative)
    snapshot_id = db.add_snapshot(device_id, session_id, trigger_reason, dtcs, samples, markdown)
    meshes: list[str] = []
    for cause in causes:
        for mesh in cause["suspect_meshes"]:
            if mesh not in meshes:
                meshes.append(mesh)
    scene = scene_for_dtcs(dtcs, latest)
    return {
        "snapshot_id": snapshot_id,
        "source": "rules+llm" if narrative else "rules",
        "summary": summary,
        "root_causes": causes,
        "suspect_meshes": meshes,
        "verification_tests": causes[0]["verification_tests"] if causes else [],
        "prompt": prompt,
        "llm_narrative_md": narrative,
        "markdown": markdown,
        "scene_command": scene,
        "dtcs": dtcs,
        "latest_pids": latest,
        "ring_sample_count": len(samples),
    }
