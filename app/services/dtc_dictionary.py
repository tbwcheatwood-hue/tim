"""Telemetry and Interface Module (T.I.M.) — OBD-II DTC dictionary and mesh map."""

from __future__ import annotations

# SAE-style descriptions. Suspect meshes match the procedural 3D assemblies.
DTC_MESH_MAP: dict[str, dict[str, list[str]]] = {
    "P0171": {
        "primary": ["maf_sensor", "intake_manifold", "vacuum_lines"],
        "secondary": ["fuel_injectors", "o2_b1s1", "throttle_body"],
    },
    "P0174": {
        "primary": ["maf_sensor", "intake_manifold", "vacuum_lines"],
        "secondary": ["o2_b1s1", "throttle_body"],
    },
    "P0172": {
        "primary": ["maf_sensor", "fuel_injectors", "o2_b1s1"],
        "secondary": ["throttle_body"],
    },
    "P0300": {"primary": ["coil_pack", "fuel_rail"], "secondary": ["crankshaft", "spark_plug_1"]},
    "P0301": {"primary": ["injector_1", "spark_plug_1"], "secondary": ["coil_pack", "piston_1"]},
    "P0302": {"primary": ["injector_2", "spark_plug_2"], "secondary": ["coil_pack", "piston_2"]},
    "P0303": {"primary": ["injector_3", "spark_plug_3"], "secondary": ["coil_pack", "piston_3"]},
    "P0304": {"primary": ["injector_4", "spark_plug_4"], "secondary": ["coil_pack", "piston_4"]},
    "P0128": {
        "primary": ["thermostat", "water_pump"],
        "secondary": ["engine_block", "coolant_temp_sensor"],
    },
    "P0125": {"primary": ["thermostat", "coolant_temp_sensor"], "secondary": ["engine_block"]},
    "P0117": {"primary": ["coolant_temp_sensor"], "secondary": ["thermostat"]},
    "P0118": {"primary": ["coolant_temp_sensor"], "secondary": ["thermostat"]},
    "P0217": {"primary": ["thermostat", "water_pump"], "secondary": ["engine_block"]},
    "P0133": {"primary": ["o2_b1s1"], "secondary": ["exhaust_manifold"]},
    "P0134": {"primary": ["o2_b1s1"], "secondary": ["exhaust_manifold"]},
    "P0135": {"primary": ["o2_b1s1"], "secondary": ["exhaust_manifold"]},
    "P0136": {"primary": ["o2_b1s2"], "secondary": ["exhaust_manifold"]},
    "P0420": {"primary": ["o2_b1s2", "exhaust_manifold"], "secondary": ["o2_b1s1"]},
    "P0101": {"primary": ["maf_sensor"], "secondary": ["intake_manifold", "vacuum_lines"]},
    "P0102": {"primary": ["maf_sensor"], "secondary": ["intake_manifold"]},
    "P0103": {"primary": ["maf_sensor"], "secondary": ["intake_manifold"]},
    "P0505": {"primary": ["iacv", "throttle_body"], "secondary": ["intake_manifold"]},
    "P0506": {"primary": ["iacv", "throttle_body"], "secondary": ["intake_manifold"]},
    "P0507": {"primary": ["iacv", "throttle_body"], "secondary": ["vacuum_lines"]},
    "P0335": {"primary": ["crankshaft"], "secondary": ["timing_belt"]},
    "P0340": {"primary": ["camshaft_intake", "cam_gear_intake"], "secondary": ["timing_belt"]},
    "P0442": {"primary": ["vacuum_lines"], "secondary": ["intake_manifold"]},
    "P0455": {"primary": ["vacuum_lines"], "secondary": ["intake_manifold"]},
}

_DEFINITIONS: dict[str, dict] = {
    "P0171": ("System Too Lean (Bank 1)", "fuel", "Unmetered air or insufficient fuel on bank 1. STFT and LTFT go positive."),
    "P0172": ("System Too Rich (Bank 1)", "fuel", "Excess fuel or a biased-rich O2 / under-reading MAF on bank 1."),
    "P0174": ("System Too Lean (Bank 2)", "fuel", "Bank 2 lean. Same physical family as P0171 on a second bank."),
    "P0300": ("Random/Multiple Cylinder Misfire Detected", "ignition", "Misfires on more than one cylinder."),
    "P0301": ("Cylinder 1 Misfire Detected", "ignition", "Cylinder 1 combustion is dropping out."),
    "P0302": ("Cylinder 2 Misfire Detected", "ignition", "Cylinder 2 combustion is dropping out."),
    "P0303": ("Cylinder 3 Misfire Detected", "ignition", "Cylinder 3 combustion is dropping out."),
    "P0304": ("Cylinder 4 Misfire Detected", "ignition", "Cylinder 4 combustion is dropping out."),
    "P0128": (
        "Coolant Thermostat (Coolant Temperature Below Thermostat Regulating Temperature)",
        "cooling",
        "SAE definition is a thermostat that does not reach closed-loop temperature, often stuck open. A climbing temperature past 108 C is the opposite physical failure (stuck closed, weak pump, or no airflow) and is what the overheating demo drives.",
    ),
    "P0125": ("Insufficient Coolant Temperature for Closed Loop", "cooling", "Engine stayed too cold for closed loop."),
    "P0117": ("Engine Coolant Temperature Circuit Low", "cooling", "ECT signal is shorted low."),
    "P0118": ("Engine Coolant Temperature Circuit High", "cooling", "ECT signal is open or shorted high."),
    "P0217": ("Engine Coolant Over Temperature Condition", "cooling", "Coolant temperature exceeded the overheat threshold."),
    "P0133": ("O2 Sensor Circuit Slow Response (Bank 1 Sensor 1)", "exhaust", "Upstream O2 is too slow to switch."),
    "P0134": ("O2 Sensor Circuit No Activity (Bank 1 Sensor 1)", "exhaust", "Upstream O2 is not switching."),
    "P0135": ("O2 Sensor Heater Circuit (Bank 1 Sensor 1)", "exhaust", "Upstream O2 heater circuit fault."),
    "P0136": ("O2 Sensor Circuit (Bank 1 Sensor 2)", "exhaust", "Downstream O2 circuit fault."),
    "P0420": ("Catalyst System Efficiency Below Threshold (Bank 1)", "exhaust", "Catalyst efficiency is low."),
    "P0101": ("Mass or Volume Air Flow Circuit Range/Performance", "intake", "MAF reading does not match engine speed and load."),
    "P0102": ("Mass or Volume Air Flow Circuit Low", "intake", "MAF signal is low."),
    "P0103": ("Mass or Volume Air Flow Circuit High", "intake", "MAF signal is high."),
    "P0505": ("Idle Control System", "intake", "Idle air control is out of range."),
    "P0506": ("Idle Control System RPM Lower Than Expected", "intake", "Idle speed is too low."),
    "P0507": ("Idle Control System RPM Higher Than Expected", "intake", "Idle speed is too high."),
    "P0335": ("Crankshaft Position Sensor A Circuit", "engine", "No reliable crank position signal."),
    "P0340": ("Camshaft Position Sensor Circuit", "valvetrain", "No reliable cam position signal."),
    "P0442": ("Evaporative Emission System Leak Detected (small leak)", "evap", "Small EVAP leak."),
    "P0455": ("Evaporative Emission System Leak Detected (large leak)", "evap", "Large EVAP leak or loose cap."),
}


def get_dtc(code: str) -> dict:
    key = (code or "").upper().replace(" ", "")
    meshes = DTC_MESH_MAP.get(key, {"primary": [], "secondary": []})
    if key in _DEFINITIONS:
        description, subsystem, summary = _DEFINITIONS[key]
        known = True
    else:
        description = "Unrecognized or manufacturer-specific diagnostic trouble code"
        subsystem = "unknown"
        summary = "No SAE definition is stored for this code. Use the service manual and freeze-frame data."
        known = False
    return {
        "code": key,
        "description": description,
        "subsystem": subsystem,
        "summary": summary,
        "known": known,
        "primary_meshes": list(meshes["primary"]),
        "secondary_meshes": list(meshes["secondary"]),
    }


def list_dtcs() -> list[dict]:
    return [get_dtc(code) for code in sorted(_DEFINITIONS)]


def meshes_for(codes: list[str]) -> dict[str, list[str]]:
    primary: list[str] = []
    secondary: list[str] = []
    for code in codes:
        info = get_dtc(code)
        for mesh in info["primary_meshes"]:
            if mesh not in primary:
                primary.append(mesh)
        for mesh in info["secondary_meshes"]:
            if mesh not in secondary and mesh not in primary:
                secondary.append(mesh)
    return {"primary": primary, "secondary": secondary}
