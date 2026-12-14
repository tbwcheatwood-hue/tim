"""Telemetry and Interface Module (T.I.M.) — vehicle profiles and default 3D hotspots."""

from __future__ import annotations

from app import db

DEFAULT_HOTSPOTS: dict[str, list[dict]] = {
    "inline4_engine": [
        {"mesh_name": "cylinder_head", "display_name": "Cylinder head", "subsystem": "valvetrain", "spec_query": "cylinder head bolt", "dtc_codes": []},
        {"mesh_name": "valve_cover", "display_name": "Valve cover", "subsystem": "valvetrain", "spec_query": "valve cover", "dtc_codes": []},
        {"mesh_name": "intake_manifold", "display_name": "Intake manifold", "subsystem": "intake", "spec_query": "intake manifold", "dtc_codes": ["P0171"]},
        {"mesh_name": "throttle_body", "display_name": "Throttle body", "subsystem": "intake", "spec_query": "throttle body", "dtc_codes": ["P0505", "P0171"]},
        {"mesh_name": "iacv", "display_name": "Idle air control valve", "subsystem": "intake", "spec_query": "idle air", "dtc_codes": ["P0505", "P0507"]},
        {"mesh_name": "maf_sensor", "display_name": "MAF sensor", "subsystem": "intake", "spec_query": "MAF", "dtc_codes": ["P0171", "P0101"]},
        {"mesh_name": "fuel_rail", "display_name": "Fuel rail", "subsystem": "fuel", "spec_query": "fuel pressure", "dtc_codes": ["P0171"]},
        {"mesh_name": "exhaust_manifold", "display_name": "Exhaust manifold", "subsystem": "exhaust", "spec_query": "exhaust manifold", "dtc_codes": ["P0133"]},
        {"mesh_name": "o2_b1s1", "display_name": "Upstream O2 sensor", "subsystem": "exhaust", "spec_query": "oxygen sensor", "dtc_codes": ["P0133", "P0134"]},
        {"mesh_name": "o2_b1s2", "display_name": "Downstream O2 sensor", "subsystem": "exhaust", "spec_query": "downstream oxygen", "dtc_codes": ["P0420"]},
        {"mesh_name": "thermostat", "display_name": "Thermostat", "subsystem": "cooling", "spec_query": "thermostat", "dtc_codes": ["P0128"]},
        {"mesh_name": "water_pump", "display_name": "Water pump", "subsystem": "cooling", "spec_query": "water pump", "dtc_codes": ["P0128", "P0217"]},
        {"mesh_name": "coolant_temp_sensor", "display_name": "Coolant temperature sensor", "subsystem": "cooling", "spec_query": "coolant temperature", "dtc_codes": ["P0118", "P0128"]},
        {"mesh_name": "alternator", "display_name": "Alternator", "subsystem": "charging", "spec_query": "alternator", "dtc_codes": []},
        {"mesh_name": "coil_pack", "display_name": "Coil pack", "subsystem": "ignition", "spec_query": "spark plug", "dtc_codes": ["P0303"]},
        {"mesh_name": "engine_block", "display_name": "Engine block", "subsystem": "engine", "spec_query": "oil capacity", "dtc_codes": ["P0128"]},
        {"mesh_name": "oil_pan", "display_name": "Oil pan", "subsystem": "engine", "spec_query": "drain plug", "dtc_codes": []},
        {"mesh_name": "crankshaft", "display_name": "Crankshaft", "subsystem": "engine", "spec_query": "crankshaft", "dtc_codes": ["P0335"]},
        {"mesh_name": "vacuum_lines", "display_name": "Vacuum lines", "subsystem": "intake", "spec_query": "vacuum", "dtc_codes": ["P0171"]},
    ],
    "brake_suspension": [
        {"mesh_name": "rotor", "display_name": "Brake rotor", "subsystem": "brake", "spec_query": "rotor", "dtc_codes": []},
        {"mesh_name": "caliper", "display_name": "Brake caliper", "subsystem": "brake", "spec_query": "caliper bracket", "dtc_codes": []},
        {"mesh_name": "wheel_hub", "display_name": "Wheel hub", "subsystem": "suspension", "spec_query": "lug nut", "dtc_codes": []},
        {"mesh_name": "strut", "display_name": "MacPherson strut", "subsystem": "suspension", "spec_query": "strut", "dtc_codes": []},
        {"mesh_name": "lower_control_arm", "display_name": "Lower control arm", "subsystem": "suspension", "spec_query": "control arm", "dtc_codes": []},
        {"mesh_name": "tie_rod_end", "display_name": "Tie rod end", "subsystem": "steering", "spec_query": "tie rod", "dtc_codes": []},
        {"mesh_name": "cv_axle", "display_name": "CV axle", "subsystem": "driveline", "spec_query": "cv axle", "dtc_codes": []},
        {"mesh_name": "ball_joint", "display_name": "Ball joint", "subsystem": "suspension", "spec_query": "ball joint", "dtc_codes": []},
    ],
    "home_plumbing_hvac": [
        {"mesh_name": "water_heater", "display_name": "Water heater", "subsystem": "plumbing", "spec_query": "water heater", "dtc_codes": []},
        {"mesh_name": "anode_rod", "display_name": "Anode rod", "subsystem": "plumbing", "spec_query": "anode", "dtc_codes": []},
        {"mesh_name": "tp_valve", "display_name": "T&P valve", "subsystem": "plumbing", "spec_query": "temperature pressure valve", "dtc_codes": []},
        {"mesh_name": "drain_valve", "display_name": "Drain valve", "subsystem": "plumbing", "spec_query": "drain valve", "dtc_codes": []},
        {"mesh_name": "macerator_pump", "display_name": "Macerator pump", "subsystem": "plumbing", "spec_query": "macerator", "dtc_codes": []},
        {"mesh_name": "check_valve", "display_name": "Check valve", "subsystem": "plumbing", "spec_query": "check valve", "dtc_codes": []},
        {"mesh_name": "utility_sink", "display_name": "Utility sink", "subsystem": "plumbing", "spec_query": "sink", "dtc_codes": []},
    ],
}

MESH_FALLBACKS = (
    ("head_bolt", "cylinder_head"),
    ("injector_", "fuel_rail"),
    ("spark_plug_", "coil_pack"),
    ("piston_", "engine_block"),
    ("hub_bolt_", "wheel_hub"),
    ("brake_pad", "caliper"),
    ("camshaft", "cylinder_head"),
    ("cam_gear", "cylinder_head"),
)


def seed_default_hotspots(device_id: int, model_id: str) -> None:
    for item in DEFAULT_HOTSPOTS.get(model_id, []):
        db.upsert_hotspot(device_id, model_id, item["mesh_name"], item)


def seed_all_default_hotspots(device_id: int) -> None:
    for model_id in DEFAULT_HOTSPOTS:
        seed_default_hotspots(device_id, model_id)


def resolve_hotspot(device_id: int, model_id: str, mesh_name: str) -> tuple[dict | None, str | None]:
    direct = db.get_hotspot(device_id, model_id, mesh_name)
    if direct:
        return direct, None
    for prefix, target in MESH_FALLBACKS:
        if mesh_name.startswith(prefix):
            found = db.get_hotspot(device_id, model_id, target)
            if found:
                return found, target
    return None, None


def profile_text(vehicle: dict | None, device: dict | None = None) -> str:
    if not vehicle and not device:
        return "No vehicle profile is stored."
    year = (vehicle or {}).get("year") or (device or {}).get("year") or ""
    make = (vehicle or {}).get("make") or (device or {}).get("make") or ""
    model = (vehicle or {}).get("model") or (device or {}).get("model") or ""
    engine = (vehicle or {}).get("engine_code") or (device or {}).get("engine_code") or ""
    vin = (vehicle or {}).get("vin") or ""
    extra = (vehicle or {}).get("profile") or {}
    bits = [bit for bit in (str(year), make, model, engine) if bit]
    text = " ".join(bits) or "Unspecified equipment"
    if vin:
        text += f", VIN {vin}"
    if extra:
        details = ", ".join(f"{key} {value}" for key, value in extra.items())
        text += f". {details}"
    return text
