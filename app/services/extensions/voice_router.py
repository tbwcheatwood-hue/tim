"""Telemetry and Interface Module (T.I.M.) — deterministic shop-floor intent router.

These patterns resolve locally, before any language model, so manual, OBD,
and diagnostic commands stay under 100 ms.
"""

from __future__ import annotations

import re

PART_ALIASES: tuple[tuple[str, str], ...] = (
    ("cylinder head bolts", "cylinder_head"),
    ("cylinder head bolt", "cylinder_head"),
    ("head bolts", "cylinder_head"),
    ("head bolt", "cylinder_head"),
    ("cylinder head", "cylinder_head"),
    ("idle air control", "iacv"),
    ("idle air", "iacv"),
    ("iacv", "iacv"),
    ("alternator", "alternator"),
    ("maf sensor", "maf_sensor"),
    ("maf", "maf_sensor"),
    ("oxygen sensor", "o2_b1s1"),
    ("o2 sensor", "o2_b1s1"),
    ("thermostat", "thermostat"),
    ("water pump", "water_pump"),
    ("intake manifold", "intake_manifold"),
    ("throttle body", "throttle_body"),
    ("throttle", "throttle_body"),
    ("fuel injector", "fuel_injectors"),
    ("valve cover", "valve_cover"),
    ("crankshaft", "crankshaft"),
    ("brake rotor", "rotor"),
    ("wheel hub", "wheel_hub"),
    ("caliper", "caliper"),
    ("tie rod", "tie_rod_end"),
    ("control arm", "lower_control_arm"),
    ("strut", "strut"),
    ("water heater", "water_heater"),
    ("anode", "anode_rod"),
    ("macerator", "macerator_pump"),
    ("check valve", "check_valve"),
)


def match_part(fragment: str) -> str | None:
    text = fragment.lower().strip(" ?.!")
    text = re.sub(r"^(the|a|an)\s+", "", text)
    for phrase, mesh in PART_ALIASES:
        if re.search(rf"\b{re.escape(phrase)}\b", text):
            return mesh
    return None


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

    if re.search(r"\bpull codes\b", lowered) or re.search(r"\b(read|scan)\s+(the\s+)?(codes|dtcs)\b", lowered):
        return _obd("pull_codes", "Pulling codes.")
    if "snapshot" in lowered or lowered in {"diagnose", "diagnose it", "run diagnosis"}:
        return _obd("snapshot", "Freezing the ring buffer and diagnosing.")
    if "inject" in lowered or lowered.startswith("demo ") or lowered.startswith("test "):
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
        return _obd("scenario", f"Test mode scenario {scenario.replace('_', ' ')}.", scenario=scenario)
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

    mesh = match_part(lowered)
    if mesh and re.search(r"\b(torque|spec|clearance|gap|interval|part number|how tight|what|what's|whats)\b", lowered):
        return {
            "intent_type": "part_spec",
            "needs_query": True,
            "response_text": None,
            "action": {
                "type": "part_spec",
                "mesh": mesh,
                "spec_query": mesh.replace("_", " "),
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
