"""Seed the Telemetry and Interface Module (T.I.M.) sample vehicle."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from app import db
from app.config import settings
from app.services.manual_service import ingest_pdf

DEMO_NAME = "1998 Honda CR-V B20B"
# Marks a device that this script made. A user device is never reused, even with the same name.
DEMO_TAG = "demo_crv"
PAGES = {
    8: "Engine oil capacity: 4.0 L of 5W-30. Drain plug torque: 39 Nm. Check the level on flat ground with the engine warm.",
    12: "Valve clearance intake: 0.18 mm. Valve clearance exhaust: 0.25 mm. Adjust only when the cam lobe is opposite the rocker.",
    15: "Spark plug torque: 18 Nm. Spark plug gap: 1.0 mm. A wide gap on cylinder 3 shows up as P0303.",
    18: "Intake manifold nut torque: 22 Nm. Inspect the MAF sensor every 48000 km. A split intake boot raises STFT at idle and sets P0171.",
    27: "Thermostat opening temperature: 76 C. Fully open by 90 C. If coolant climbs past 108 C under load, the thermostat is not feeding the radiator. Check the water pump weep hole.",
    33: "Upstream oxygen sensor Bank 1 Sensor 1 should switch between 0.1 V and 0.9 V several times a second. Slow response sets P0133. Part number 36531-P2A-A01. Service interval 160000 km.",
    36: "Wheel lug nut torque: 108 Nm. Caliper bracket bolt torque: 108 Nm. Rotor minimum thickness: 10.0 mm. Hub bolts follow the numbered sequence.",
    42: "Cylinder head bolt torque: 63 Nm in two steps. Cylinder head bolt first step: 29 Nm. Tighten from the center outward.",
}
SPECS = [
    ("Cylinder head bolt torque", "63", "Nm", 42, "cylinder_head", None),
    ("Cylinder head bolt first step", "29", "Nm", 42, "cylinder_head", None),
    ("Intake manifold nut torque", "22", "Nm", 18, "intake_manifold", None),
    ("Engine oil capacity", "4.0", "L", 8, "engine_block", None),
    ("Drain plug torque", "39", "Nm", 8, "oil_pan", None),
    ("Spark plug torque", "18", "Nm", 15, "coil_pack", None),
    ("Spark plug gap", "1.0", "mm", 15, "spark_plug_3", None),
    ("Valve clearance intake", "0.18", "mm", 12, "cylinder_head", None),
    ("Valve clearance exhaust", "0.25", "mm", 12, "cylinder_head", None),
    ("Thermostat opening temperature", "76", "C", 27, "thermostat", None),
    ("Wheel lug nut torque", "108", "Nm", 36, "wheel_hub", None),
    ("Caliper bracket bolt torque", "108", "Nm", 36, "caliper", None),
    ("Rotor minimum thickness", "10.0", "mm", 36, "rotor", None),
]


def build_manual(path: Path) -> None:
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=18)
    for number in range(1, 49):
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 14)
        pdf.cell(0, 10, f"Telemetry and Interface Module (T.I.M.) sample manual  page {number}", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_font("Helvetica", size=12)
        pdf.multi_cell(0, 8, PAGES.get(number, f"Reference notes for the 1998 Honda CR-V B20B. Page {number}."))
    pdf.output(str(path))


def _free_name(taken: set[str]) -> str:
    if DEMO_NAME not in taken:
        return DEMO_NAME
    candidate = f"{DEMO_NAME} (sample)"
    number = 2
    while candidate in taken:
        candidate = f"{DEMO_NAME} (sample {number})"
        number += 1
    return candidate


def seed_demo() -> dict:
    db.init_db()
    devices = db.list_devices()
    existing = next((device for device in devices if device.get("seed_tag") == DEMO_TAG), None)
    if existing:
        device_id = existing["id"]
        device_name = existing["name"]
    else:
        device_name = _free_name({device["name"] for device in devices})
        device = db.create_device(
            device_name,
            kind="vehicle",
            year=1998,
            make="Honda",
            model="CR-V",
            engine_code="B20B",
            notes="Sample vehicle. Add your own manual, then save the figures you use.",
            seed_tag=DEMO_TAG,
        )
        device_id = device["id"]
    db.upsert_vehicle(
        device_id,
        {
            "year": 1998,
            "make": "Honda",
            "model": "CR-V",
            "engine_code": "B20B",
            "profile": {
                "displacement_l": 2.0,
                "fuel": "gasoline",
                "valvetrain": "DOHC inline-4",
                "obd": "OBD-II",
            },
        },
    )
    manuals = db.list_manuals(device_id)
    if not manuals:
        folder = settings.data_dir / "seed"
        folder.mkdir(parents=True, exist_ok=True)
        pdf_path = folder / "crv-b20b-demo.pdf"
        build_manual(pdf_path)
        ingest_pdf(device_id, "CR-V-B20B-demo-manual.pdf", pdf_path.read_bytes())
        manuals = db.list_manuals(device_id)
    manual_id = manuals[0]["id"] if manuals else None
    for name, value, unit, page, mesh, part in SPECS:
        db.upsert_spec(device_id, name, value, unit, page, manual_id, part, 1, mesh)
    if not db.list_maintenance(device_id, "cylinder_head"):
        db.add_maintenance(device_id, "Valve clearance inspected at 188000 km and left in spec.", "cylinder_head")
    return {
        "device_id": device_id,
        "name": device_name,
        "path": f"/devices/{device_id}",
        "scenario": "vacuum_leak_p0171",
        "manual_id": manual_id,
    }


if __name__ == "__main__":
    info = seed_demo()
    print(f"Telemetry and Interface Module (T.I.M.) sample device {info['device_id']}")
    print(f"Device path: {info['path']}")
