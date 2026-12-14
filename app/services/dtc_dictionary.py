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


# Stateful diagnostic decision trees. Every step names the PID check that proves
# it, the torque spec it needs, and the manual page and 3D part that show it, so
# the HUD, the manual pane and the lab all follow the same step.
# next_on_pass / next_on_fail point at another step_id in the same tree; None
# means the tree is finished.
DIAGNOSTIC_TREES: dict[str, dict] = {
    "P0171": {
        "code": "P0171",
        "title": "System Too Lean (Bank 1)",
        "summary": "Unmetered air or low fuel delivery on bank 1. Prove the leak before replacing parts.",
        "steps": [
            {
                "step_id": "vacuum_leak_test",
                "title": "Vacuum leak test",
                "instruction": "With the engine idling, puff propane or carb cleaner around the intake boot, "
                "manifold gasket, and vacuum lines while watching STFT. Trims that fall prove a leak.",
                "expected_pid_check": {"pid": "stft_b1", "op": "<", "threshold": 10.0},
                "torque_spec": None,
                "manual_page": 18,
                "part_3d_id": "vacuum_lines",
                "next_on_pass": "maf_check",
                "next_on_fail": "maf_check",
            },
            {
                "step_id": "maf_check",
                "title": "MAF signal check",
                "instruction": "At warm idle, compare MAF grams per second with RPM. Under 2 g/s at 800 rpm "
                "points at a dirty or failed MAF. Clean the element, then re-read.",
                "expected_pid_check": {"pid": "maf_gs", "op": ">", "threshold": 2.0},
                "torque_spec": None,
                "manual_page": 12,
                "part_3d_id": "maf_sensor",
                "next_on_pass": "fuel_pressure",
                "next_on_fail": "fuel_pressure",
            },
            {
                "step_id": "fuel_pressure",
                "title": "Fuel pressure check",
                "instruction": "Tee a gauge into the rail. Read key-on pressure, then idle pressure. A reading under "
                "spec points at the pump, filter, or a restricted line.",
                "expected_pid_check": {"pid": "ltft_b1", "op": "<", "threshold": 10.0},
                "torque_spec": "Fuel rail bolt 20 Nm",
                "manual_page": 24,
                "part_3d_id": "fuel_rail",
                "next_on_pass": "conclusion",
                "next_on_fail": "conclusion",
            },
            {
                "step_id": "conclusion",
                "title": "Close out the lean code",
                "instruction": "Trims under 10% after the repair: clear the code and drive a 20 minute mixed cycle. "
                "A lean code that returns means the leak was only partly sealed.",
                "expected_pid_check": None,
                "torque_spec": None,
                "manual_page": 18,
                "part_3d_id": "intake_manifold",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0174": {
        "code": "P0174",
        "title": "System Too Lean (Bank 2)",
        "summary": "Same physical family as P0171 on the second bank. Check bank 2 intake and fuel delivery.",
        "steps": [
            {
                "step_id": "bank2_smoke",
                "title": "Bank 2 intake smoke test",
                "instruction": "Smoke-test the bank 2 intake tract and listen at the manifold flange.",
                "expected_pid_check": {"pid": "ltft_b1", "op": "<", "threshold": 10.0},
                "torque_spec": None,
                "manual_page": 18,
                "part_3d_id": "intake_manifold",
                "next_on_pass": "bank2_fuel",
                "next_on_fail": "bank2_fuel",
            },
            {
                "step_id": "bank2_fuel",
                "title": "Bank 2 fuel delivery",
                "instruction": "Compare bank 1 and bank 2 injector resistance and rail pressure.",
                "expected_pid_check": None,
                "torque_spec": "Fuel rail bolt 20 Nm",
                "manual_page": 24,
                "part_3d_id": "fuel_rail",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0300": {
        "code": "P0300",
        "title": "Random/Multiple Cylinder Misfire",
        "summary": "Misfires on more than one cylinder. Find the shared cause before touching plugs.",
        "steps": [
            {
                "step_id": "coil_swap",
                "title": "Coil and plug swap",
                "instruction": "Swap the coil pack and plugs side to side. A misfire that moves follows the part.",
                "expected_pid_check": {"pid": "misfire_count", "op": "==", "threshold": 0.0},
                "torque_spec": "Spark plug 25 Nm",
                "manual_page": 31,
                "part_3d_id": "coil_pack",
                "next_on_pass": "compression",
                "next_on_fail": "compression",
            },
            {
                "step_id": "compression",
                "title": "Compression test",
                "instruction": "Dry compression on all four cylinders, then a wet test on the low one.",
                "expected_pid_check": None,
                "torque_spec": "Cylinder head bolt 63 Nm",
                "manual_page": 42,
                "part_3d_id": "engine_block",
                "next_on_pass": "injector_balance",
                "next_on_fail": "injector_balance",
            },
            {
                "step_id": "injector_balance",
                "title": "Injector balance",
                "instruction": "Compare injector resistance and listen to each injector with a stethoscope at idle.",
                "expected_pid_check": {"pid": "ltft_b1", "op": "<", "threshold": 10.0},
                "torque_spec": None,
                "manual_page": 26,
                "part_3d_id": "fuel_rail",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0303": {
        "code": "P0303",
        "title": "Cylinder 3 Misfire Detected",
        "summary": "Single-cylinder miss on cylinder 3. Move the part, do not guess it.",
        "steps": [
            {
                "step_id": "cyl3_coil",
                "title": "Swap the cylinder 3 coil",
                "instruction": "Swap the cylinder 3 coil with cylinder 1 and re-read the codes.",
                "expected_pid_check": {"pid": "misfire_count", "op": "==", "threshold": 0.0},
                "torque_spec": "Spark plug 25 Nm",
                "manual_page": 31,
                "part_3d_id": "coil_pack",
                "next_on_pass": None,
                "next_on_fail": "cyl3_compression",
            },
            {
                "step_id": "cyl3_compression",
                "title": "Cylinder 3 compression",
                "instruction": "Compression and leak-down on cylinder 3 against cylinder 2.",
                "expected_pid_check": None,
                "torque_spec": "Cylinder head bolt 63 Nm",
                "manual_page": 42,
                "part_3d_id": "engine_block",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0301": {
        "code": "P0301",
        "title": "Cylinder 1 Misfire Detected",
        "summary": "Single-cylinder miss on cylinder 1.",
        "steps": [
            {
                "step_id": "cyl1_coil",
                "title": "Swap the cylinder 1 coil",
                "instruction": "Swap the cylinder 1 coil with cylinder 2 and re-read the codes.",
                "expected_pid_check": {"pid": "misfire_count", "op": "==", "threshold": 0.0},
                "torque_spec": "Spark plug 25 Nm",
                "manual_page": 31,
                "part_3d_id": "coil_pack",
                "next_on_pass": None,
                "next_on_fail": "cyl1_compression",
            },
            {
                "step_id": "cyl1_compression",
                "title": "Cylinder 1 compression",
                "instruction": "Compression and leak-down on cylinder 1 against cylinder 2.",
                "expected_pid_check": None,
                "torque_spec": "Cylinder head bolt 63 Nm",
                "manual_page": 42,
                "part_3d_id": "engine_block",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0302": {
        "code": "P0302",
        "title": "Cylinder 2 Misfire Detected",
        "summary": "Single-cylinder miss on cylinder 2.",
        "steps": [
            {
                "step_id": "cyl2_coil",
                "title": "Swap the cylinder 2 coil",
                "instruction": "Swap the cylinder 2 coil with cylinder 1 and re-read the codes.",
                "expected_pid_check": {"pid": "misfire_count", "op": "==", "threshold": 0.0},
                "torque_spec": "Spark plug 25 Nm",
                "manual_page": 31,
                "part_3d_id": "coil_pack",
                "next_on_pass": None,
                "next_on_fail": "cyl2_compression",
            },
            {
                "step_id": "cyl2_compression",
                "title": "Cylinder 2 compression",
                "instruction": "Compression and leak-down on cylinder 2 against cylinder 1.",
                "expected_pid_check": None,
                "torque_spec": "Cylinder head bolt 63 Nm",
                "manual_page": 42,
                "part_3d_id": "engine_block",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0304": {
        "code": "P0304",
        "title": "Cylinder 4 Misfire Detected",
        "summary": "Single-cylinder miss on cylinder 4.",
        "steps": [
            {
                "step_id": "cyl4_coil",
                "title": "Swap the cylinder 4 coil",
                "instruction": "Swap the cylinder 4 coil with cylinder 1 and re-read the codes.",
                "expected_pid_check": {"pid": "misfire_count", "op": "==", "threshold": 0.0},
                "torque_spec": "Spark plug 25 Nm",
                "manual_page": 31,
                "part_3d_id": "coil_pack",
                "next_on_pass": None,
                "next_on_fail": "cyl4_compression",
            },
            {
                "step_id": "cyl4_compression",
                "title": "Cylinder 4 compression",
                "instruction": "Compression and leak-down on cylinder 4 against cylinder 3.",
                "expected_pid_check": None,
                "torque_spec": "Cylinder head bolt 63 Nm",
                "manual_page": 42,
                "part_3d_id": "engine_block",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0128": {
        "code": "P0128",
        "title": "Coolant Thermostat Below Regulating Temperature",
        "summary": "The engine does not reach closed-loop temperature, or the signal lies about it.",
        "steps": [
            {
                "step_id": "hose_delta",
                "title": "Upper and lower hose temperature",
                "instruction": "Infrared both radiator hoses after a 10 minute idle. A cold lower hose with a hot upper hose "
                "means the thermostat stays shut.",
                "expected_pid_check": {"pid": "coolant_temp_c", "op": ">", "threshold": 82.0},
                "torque_spec": "Thermostat housing bolt 22 Nm",
                "manual_page": 36,
                "part_3d_id": "thermostat",
                "next_on_pass": None,
                "next_on_fail": "sensor_check",
            },
            {
                "step_id": "sensor_check",
                "title": "Coolant sensor check",
                "instruction": "Multimeter the coolant-temperature sensor against the resistance chart at two known temperatures.",
                "expected_pid_check": {"pid": "coolant_temp_c", "op": ">", "threshold": 82.0},
                "torque_spec": None,
                "manual_page": 38,
                "part_3d_id": "coolant_temp_sensor",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0217": {
        "code": "P0217",
        "title": "Engine Coolant Over Temperature",
        "summary": "Heat is going in faster than the system rejects it. Stop the engine before the head warps.",
        "steps": [
            {
                "step_id": "fan_and_flow",
                "title": "Fan and coolant flow",
                "instruction": "Confirm the fan runs with the engine hot and that coolant returns to the radiator. "
                "A cold radiator with a hot engine means the thermostat is stuck closed.",
                "expected_pid_check": {"pid": "coolant_temp_c", "op": "<", "threshold": 105.0},
                "torque_spec": None,
                "manual_page": 36,
                "part_3d_id": "thermostat",
                "next_on_pass": None,
                "next_on_fail": "water_pump",
            },
            {
                "step_id": "water_pump",
                "title": "Water pump and belt",
                "instruction": "Check the weep hole for coolant and the belt for slip. A slipping belt drops flow at idle.",
                "expected_pid_check": {"pid": "coolant_temp_c", "op": "<", "threshold": 105.0},
                "torque_spec": None,
                "manual_page": 40,
                "part_3d_id": "water_pump",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0133": {
        "code": "P0133",
        "title": "O2 Sensor Circuit Slow Response (Bank 1 Sensor 1)",
        "summary": "The upstream sensor is too slow to switch, so the fuel loop lags.",
        "steps": [
            {
                "step_id": "heater_circuit",
                "title": "Heater circuit",
                "instruction": "Key on, engine off: confirm 12 V at the sensor heater feed and a good ground.",
                "expected_pid_check": {"pid": "o2_b1s1_v", "op": ">", "threshold": 0.2},
                "torque_spec": "O2 sensor 44 Nm",
                "manual_page": 48,
                "part_3d_id": "o2_b1s1",
                "next_on_pass": None,
                "next_on_fail": "exhaust_leak",
            },
            {
                "step_id": "exhaust_leak",
                "title": "Exhaust leak ahead of the sensor",
                "instruction": "Listen and feel for a leak at the manifold flange before replacing the sensor.",
                "expected_pid_check": None,
                "torque_spec": "Exhaust manifold nut 30 Nm",
                "manual_page": 46,
                "part_3d_id": "exhaust_manifold",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0134": {
        "code": "P0134",
        "title": "O2 Sensor Circuit No Activity (Bank 1 Sensor 1)",
        "summary": "The upstream sensor sits on its bias voltage and never switches.",
        "steps": [
            {
                "step_id": "voltage_freeze",
                "title": "Confirm the flat signal",
                "instruction": "Watch the live PID at 2500 rpm. A sensor pinned at about 0.45 V is dead, not lazy.",
                "expected_pid_check": {"pid": "o2_b1s1_v", "op": ">", "threshold": 0.2},
                "torque_spec": "O2 sensor 44 Nm",
                "manual_page": 48,
                "part_3d_id": "o2_b1s1",
                "next_on_pass": None,
                "next_on_fail": "replace_sensor",
            },
            {
                "step_id": "replace_sensor",
                "title": "Replace and re-check",
                "instruction": "Replace the sensor, clear the code, and confirm the PID swings 0.1 to 0.9 V within 30 seconds.",
                "expected_pid_check": None,
                "torque_spec": "O2 sensor 44 Nm",
                "manual_page": 48,
                "part_3d_id": "o2_b1s1",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0505": {
        "code": "P0505",
        "title": "Idle Control System",
        "summary": "Idle air control is out of range, so idle speed hunts or hangs.",
        "steps": [
            {
                "step_id": "throttle_clean",
                "title": "Clean the throttle body",
                "instruction": "Clean the throttle plate and bore, then relearn idle. Carbon at the plate is the usual cause.",
                "expected_pid_check": {"pid": "rpm", "op": ">", "threshold": 600.0},
                "torque_spec": None,
                "manual_page": 14,
                "part_3d_id": "throttle_body",
                "next_on_pass": None,
                "next_on_fail": "iacv_check",
            },
            {
                "step_id": "iacv_check",
                "title": "IAC valve check",
                "instruction": "Ohm the IAC valve winding and confirm it clicks with key-on. Replace if open.",
                "expected_pid_check": None,
                "torque_spec": None,
                "manual_page": 16,
                "part_3d_id": "iacv",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
    "P0420": {
        "code": "P0420",
        "title": "Catalyst System Efficiency Below Threshold (Bank 1)",
        "summary": "The downstream sensor mirrors the upstream one: the catalyst is not storing oxygen.",
        "steps": [
            {
                "step_id": "downstream_compare",
                "title": "Compare both sensors",
                "instruction": "At 2500 rpm, compare bank 1 sensor 1 and sensor 2 switching. Sensor 2 should stay steady.",
                "expected_pid_check": {"pid": "o2_b1s2_v", "op": ">", "threshold": 0.4},
                "torque_spec": None,
                "manual_page": 50,
                "part_3d_id": "o2_b1s2",
                "next_on_pass": None,
                "next_on_fail": "catalyst_test",
            },
            {
                "step_id": "catalyst_test",
                "title": "Catalyst temperature test",
                "instruction": "Infrared the catalyst inlet and outlet. An outlet cooler than the inlet means no conversion.",
                "expected_pid_check": None,
                "torque_spec": None,
                "manual_page": 52,
                "part_3d_id": "exhaust_manifold",
                "next_on_pass": None,
                "next_on_fail": None,
            },
        ],
    },
}
