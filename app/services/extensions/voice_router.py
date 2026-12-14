"""Telemetry and Interface Module (T.I.M.) — deterministic shop-floor intent router.

These patterns resolve locally, before any language model, so camera, manual,
and simulator commands stay under 100 ms.
"""

from __future__ import annotations

import re

PART_ALIASES: tuple[tuple[str, str, bool], ...] = (
    ("cylinder head bolts", "cylinder_head", True),
    ("cylinder head bolt", "cylinder_head", True),
    ("head bolts", "cylinder_head", True),
    ("head bolt", "cylinder_head", True),
    ("cylinder head", "cylinder_head", False),
    ("idle air control", "iacv", False),
    ("idle air", "iacv", False),
    ("iacv", "iacv", False),
    ("alternator", "alternator", False),
    ("maf sensor", "maf_sensor", False),
    ("maf", "maf_sensor", False),
    ("oxygen sensor", "o2_b1s1", False),
    ("o2 sensor", "o2_b1s1", False),
    ("thermostat", "thermostat", False),
    ("water pump", "water_pump", False),
    ("intake manifold", "intake_manifold", False),
    ("throttle body", "throttle_body", False),
    ("throttle", "throttle_body", False),
    ("fuel injector", "fuel_injectors", False),
    ("valve cover", "valve_cover", False),
    ("crankshaft", "crankshaft", False),
    ("brake rotor", "rotor", False),
    ("wheel hub", "wheel_hub", True),
    ("caliper", "caliper", False),
    ("tie rod", "tie_rod_end", False),
    ("control arm", "lower_control_arm", False),
    ("strut", "strut", False),
    ("water heater", "water_heater", False),
    ("anode", "anode_rod", False),
    ("macerator", "macerator_pump", False),
    ("check valve", "check_valve", False),
)


def match_part(fragment: str) -> tuple[str | None, bool]:
    text = fragment.lower().strip(" ?.!")
    text = re.sub(r"^(the|a|an)\s+", "", text)
    for phrase, mesh, torque in PART_ALIASES:
        if re.search(rf"\b{re.escape(phrase)}\b", text):
            return mesh, torque
    return None, False


def _scene(response: str, explode=None, view=None, isolate=None, focus=None, torque=False, highlight=None) -> dict:
    return {
        "intent_type": "scene",
        "needs_query": False,
        "response_text": response,
        "action": {
            "type": "scene_command",
            "explode": explode,
            "view": view,
            "isolate": isolate,
            "focus": focus,
            "torque_sequence": torque,
            "highlight": highlight or [],
        },
    }


def _obd(command: str, response: str, **extra) -> dict:
    return {
        "intent_type": "obd",
        "needs_query": False,
        "response_text": response,
        "action": {"type": "obd", "command": command, **extra},
    }


def _manual(action: str, response: str, page: int | None = None, highlight: str = "") -> dict:
    return {
        "intent_type": "manual",
        "needs_query": False,
        "response_text": response,
        "action": {"type": "manual_sync", "action": action, "page": page, "highlight": highlight},
    }


def route(text: str) -> dict:
    raw = " ".join((text or "").split())
    lowered = raw.lower().strip()
    if not lowered:
        return {
            "intent_type": "unknown",
            "needs_query": False,
            "response_text": "I did not hear a command.",
            "action": {"type": "none"},
        }

    if re.search(r"\b(explode|blow apart)\b", lowered):
        percent = re.search(r"(\d{1,3})\s*(?:%|percent)", lowered)
        factor = (int(percent.group(1)) / 100.0) if percent else 0.65
        factor = max(0.0, min(1.0, factor))
        return _scene(f"Explode factor {int(round(factor * 100))} percent.", explode=factor)

    if re.search(r"\b(reassemble|collapse|button up)\b", lowered):
        return _scene("Reassembling.", explode=0.0, isolate=None, focus=None)

    if re.search(r"\bx-?ray\b", lowered) or "cutaway" in lowered:
        return _scene("X-ray cutaway.", view="xray")
    if "wireframe" in lowered or "blueprint" in lowered:
        return _scene("Wireframe blueprint.", view="wireframe")
    if re.search(r"\b(solid mode|solid view|metallic|pbr)\b", lowered):
        return _scene("Solid metallic view.", view="solid")

    if "torque sequence" in lowered:
        return _scene(
            "Showing the head bolt torque sequence.",
            explode=0.5,
            focus="cylinder_head",
            isolate="cylinder_head",
            torque=True,
        )

    isolate = re.search(r"\b(?:isolate|solo)\b\s+(?:the\s+)?(.+)$", lowered)
    if isolate:
        mesh, torque = match_part(isolate.group(1))
        target = mesh or re.sub(r"[^a-z0-9]+", "_", isolate.group(1).strip()).strip("_")
        return _scene(f"Isolating {target.replace('_', ' ')}.", isolate=target, focus=target, torque=torque, explode=0.45)

    focus = re.search(r"\bfocus(?:\s+on)?\s+(?:the\s+)?(.+)$", lowered)
    if focus:
        mesh, torque = match_part(focus.group(1))
        target = mesh or re.sub(r"[^a-z0-9]+", "_", focus.group(1).strip()).strip("_")
        return _scene(f"Focusing on {target.replace('_', ' ')}.", focus=target, torque=torque)

    if re.search(r"\bpull codes\b", lowered) or re.search(r"\b(read|scan)\s+(the\s+)?(codes|dtcs)\b", lowered):
        return _obd("pull_codes", "Pulling codes.")
    if "snapshot" in lowered or lowered in {"diagnose", "diagnose it", "run diagnosis"}:
        return _obd("snapshot", "Freezing the ring buffer and diagnosing.")
    if "inject" in lowered or lowered.startswith("demo "):
        if any(word in lowered for word in ("vacuum", "p0171", "lean")):
            scenario = "vacuum_leak_p0171"
        elif any(word in lowered for word in ("misfire", "p0303")):
            scenario = "misfire_cyl3_p0303"
        elif any(word in lowered for word in ("overheat", "thermostat", "p0128")):
            scenario = "overheating_thermostat_p0128"
        elif any(word in lowered for word in ("lazy", "p0133")) or "o2" in lowered:
            scenario = "lazy_o2_sensor_p0133"
        elif "healthy" in lowered:
            scenario = "healthy_idle"
        else:
            scenario = "healthy_idle"
        return _obd("scenario", f"Injecting {scenario.replace('_', ' ')}.", scenario=scenario)
    if re.search(r"\bclear fault\b", lowered) or re.search(r"\b(clear|erase)\b.+\b(codes|dtcs|faults?)\b", lowered):
        return _obd("clear", "Clearing the fault.")

    page = re.search(r"\bpage\s+(\d+)\b", lowered)
    if page and re.search(r"\b(open|show|manual|go|jump)\b", lowered):
        number = int(page.group(1))
        return _manual("open", f"Opening manual page {number}.", page=number)
    if re.search(r"\bnext page\b", lowered):
        return _manual("next", "Next page.")
    if re.search(r"\b(previous|prev) page\b", lowered):
        return _manual("prev", "Previous page.")
    if re.search(r"\bclose (the )?manual\b", lowered):
        return _manual("close", "Closing the manual.")

    mesh, torque = match_part(lowered)
    if mesh and re.search(r"\b(torque|spec|clearance|gap|interval|part number|how tight|what|what's|whats)\b", lowered):
        scene = _scene(
            "",
            explode=0.45,
            focus=mesh,
            isolate=mesh,
            torque=torque or ("bolt" in lowered and "head" in lowered),
        )["action"]
        return {
            "intent_type": "part_spec",
            "needs_query": True,
            "response_text": None,
            "action": {
                "type": "part_spec",
                "mesh": mesh,
                "spec_query": mesh.replace("_", " "),
                "scene": scene,
                "manual": {"type": "manual_sync", "action": "open", "page": None, "highlight": mesh.replace("_", " ")},
            },
        }

    if "?" in raw or re.search(r"\b(what|why|how|when|where)\b", lowered):
        return {
            "intent_type": "diagnostic",
            "needs_query": True,
            "response_text": None,
            "action": {"type": "diagnostic", "question": raw},
        }
    return {
        "intent_type": "unknown",
        "needs_query": True,
        "response_text": None,
        "action": {"type": "diagnostic", "question": raw},
    }
