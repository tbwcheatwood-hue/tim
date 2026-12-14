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
    text = (fragment or "").lower().strip(" ?.!")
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


# ------------------------------------------------------------- new intents ----
#
# These resolve before any model, so a mechanic with both hands inside an engine
# bay can step a diagnostic tree, move the camera, or start a recording in
# under 100 ms.

_TREE_COMMANDS: tuple[tuple[str, str, str], ...] = (
    (r"\b(mark|set)\s+(it\s+|that\s+)?passed\b|\bstep passed\b|\bthat passed\b", "pass", "Marked the step as passed."),
    (r"\b(mark|set)\s+(it\s+|that\s+)?failed\b|\bstep failed\b|\bthat failed\b", "fail", "Marked the step as failed."),
    (r"\b(previous|prev)\s+step\b|\bgo\s+back\s+(a\s+)?step\b", "prev", "Previous step."),
    (r"\bnext\s+step\b", "next", "Next step."),
    (r"\b(restart|start\s+over)\s+(the\s+)?(tree|diagnosis)\b", "restart", "Restarting the tree."),
)


def _tree_command(lowered: str) -> dict | None:
    for pattern, command, response in _TREE_COMMANDS:
        if re.search(pattern, lowered):
            return {
                "intent_type": "diagnostic_tree",
                "needs_query": False,
                "response_text": response,
                "action": {"type": "tree", "command": command},
            }
    if re.search(r"\bsay that again\b|\brepeat that\b", lowered) or re.search(
        r"\brepeat\b.*\b(torque|spec)\b", lowered
    ):
        return {
            "intent_type": "diagnostic_tree",
            "needs_query": False,
            "response_text": "Repeating the torque spec.",
            "action": {"type": "tree_repeat", "command": "repeat"},
        }
    return None


def _recording_command(lowered: str) -> dict | None:
    if re.search(r"\bstart\s+(the\s+)?recording\b", lowered):
        return {
            "intent_type": "obd",
            "needs_query": False,
            "response_text": "Recording live telemetry.",
            "action": {"type": "obd", "command": "record_start"},
        }
    if re.search(r"\bstop\s+(the\s+)?recording\b", lowered):
        return {
            "intent_type": "obd",
            "needs_query": False,
            "response_text": "Recording stopped.",
            "action": {"type": "obd", "command": "record_stop"},
        }
    return None


def _lab3d(command: str, response: str, explode: float | None = None, part_id: str | None = None) -> dict:
    action: dict = {"type": "lab3d", "command": command}
    if explode is not None:
        action["explode"] = max(0.0, min(1.0, explode))
    if part_id:
        action["part_id"] = part_id
    return {
        "intent_type": "lab3d",
        "needs_query": False,
        "response_text": response,
        "action": action,
    }


def route(text: str) -> dict:
    # Transcripts arrive from the browser, the microphone and the model: coerce
    # anything non-string so an odd payload cannot raise inside the router.
    raw = " ".join(str(text or "").split())
    lowered = raw.lower().strip()
    if not lowered:
        return {
            "intent_type": "unknown",
            "needs_query": False,
            "response_text": "I did not hear a command.",
            "action": {"type": "none"},
        }

    tree = _tree_command(lowered)
    if tree:
        return tree
    recording = _recording_command(lowered)
    if recording:
        return recording

    if re.search(r"\b(explode|expand|open)\s+(the\s+)?view\b", lowered):
        return _lab3d("explode", "Exploding the view.", explode=0.65)
    if re.search(r"\b(reset|recentre|recenter)\s+(the\s+)?(view|camera)\b", lowered):
        return _lab3d("reset", "View reset.")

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
        result = _scene(f"Isolating {target.replace('_', ' ')}.", isolate=target, focus=target, torque=torque, explode=0.45)
        result["action"]["lab3d"] = {"type": "lab3d", "command": "focus", "part_id": target, "explode": 0.45}
        return result

    focus = re.search(r"\bfocus(?:\s+on)?\s+(?:the\s+)?(.+)$", lowered)
    if focus:
        mesh, torque = match_part(focus.group(1))
        target = mesh or re.sub(r"[^a-z0-9]+", "_", focus.group(1).strip()).strip("_")
        result = _scene(f"Focusing on {target.replace('_', ' ')}.", focus=target, torque=torque)
        result["action"]["lab3d"] = {"type": "lab3d", "command": "focus", "part_id": target}
        return result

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
                "lab3d": {"type": "lab3d", "command": "focus", "part_id": mesh, "explode": 0.45},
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
