"""Telemetry and Interface Module (T.I.M.) — vehicle profiles, ledger and intervals."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from app import db
from app.config import settings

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


# ------------------------------------------------------------- ledger ----


_PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif"}


def save_maintenance_photo(device_id: int, filename: str, data: bytes) -> str:
    """Stores a repair photo under the data directory and returns its relative path.

    Only image suffixes are accepted. The app serves this file back on its own
    origin, so a stored .svg or .html would run script inside the shop floor.
    """
    suffix = Path(filename or "").suffix.lower() or ".jpg"
    if suffix not in _PHOTO_SUFFIXES:
        raise ValueError("Attach a JPG, PNG, WebP, GIF or HEIC photo.")
    if not data:
        raise ValueError("The photo was empty.")
    if len(data) > settings.max_photo_bytes:
        raise ValueError("That photo is larger than the upload limit.")
    folder = settings.data_dir / "photos" / str(int(device_id))
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{suffix}"
    (folder / name).write_bytes(data)
    return f"photos/{int(device_id)}/{name}"


def maintenance_entry_payload(device_id: int) -> dict:
    """Every ledger entry plus the totals the ledger panel shows."""
    entries = db.list_maintenance_entries(device_id)
    total = 0.0
    by_category: dict[str, int] = {}
    mileage: int | None = None
    for entry in entries:
        cost = entry.get("cost")
        if isinstance(cost, (int, float)):
            total += float(cost)
        category = entry.get("category") or "other"
        by_category[category] = by_category.get(category, 0) + 1
        value = entry.get("mileage")
        if isinstance(value, int) and (mileage is None or value > mileage):
            mileage = value
    return {
        "entries": entries,
        "totals": {"count": len(entries), "cost": round(total, 2), "by_category": by_category},
        "last_mileage": mileage,
    }


def latest_mileage(vehicle_id: int) -> int | None:
    """Highest odometer reading recorded in this vehicle's ledger."""
    best: int | None = None
    for entry in db.list_maintenance_entries(vehicle_id):
        value = entry.get("mileage")
        if isinstance(value, int) and (best is None or value > best):
            best = value
    return best


# ---------------------------------------------------------- intervals ----


def _parse_date(raw) -> date | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def compute_due_intervals(
    vehicle_id: int,
    current_mileage: int | None = None,
    today: date | None = None,
) -> list[dict]:
    """Due/overdue state for every service interval of one vehicle.

    ``due_soon`` means within 500 miles or 30 days; anything past either limit is
    ``overdue``. Remaining values are negative once the interval has passed.
    """
    reference = today or date.today()
    mileage = current_mileage if isinstance(current_mileage, int) else latest_mileage(vehicle_id)
    results: list[dict] = []
    for row in db.list_service_intervals(vehicle_id):
        last_mileage = row.get("last_mileage")
        interval_miles = row.get("interval_miles")
        interval_days = row.get("interval_days")
        last_date = _parse_date(row.get("last_date"))
        due_mileage = (
            int(last_mileage) + int(interval_miles)
            if isinstance(last_mileage, int) and isinstance(interval_miles, int)
            else None
        )
        due_day = last_date + timedelta(days=int(interval_days)) if last_date and isinstance(interval_days, int) else None
        due_date = due_day.isoformat() if due_day else None
        remaining_miles = due_mileage - mileage if due_mileage is not None and mileage is not None else None
        remaining_days = (due_day - reference).days if due_day is not None else None
        if (remaining_miles is not None and remaining_miles < 0) or (remaining_days is not None and remaining_days < 0):
            status = "overdue"
        elif (remaining_miles is not None and remaining_miles <= 500) or (remaining_days is not None and remaining_days <= 30):
            status = "due_soon"
        else:
            status = "ok"
        results.append({
            "id": row.get("id"),
            "task_name": row.get("task_name"),
            "status": status,
            "remaining_miles": remaining_miles,
            "remaining_days": remaining_days,
            "due_mileage": due_mileage,
            "due_date": due_date,
            "last_mileage": last_mileage,
            "last_date": row.get("last_date"),
            "interval_miles": interval_miles,
            "interval_days": interval_days,
            "manual_page": row.get("manual_page"),
            "part_3d_id": row.get("part_3d_id"),
            "current_mileage": mileage,
        })
    rank = {"overdue": 0, "due_soon": 1, "ok": 2}
    results.sort(key=lambda item: (rank.get(item["status"], 3), item["task_name"] or ""))
    return results


def upsert_interval_for_mesh(
    device_id: int,
    mesh_name: str,
    task_name: str,
    interval_miles: int | None = None,
    interval_days: int | None = None,
    manual_page: int | None = None,
    part_3d_id: str | None = None,
) -> dict:
    """Writes one service interval, binding it to the part's 3D hotspot when known."""
    hotspot = next(
        (row for row in db.list_hotspots(device_id) if row.get("mesh_name") == mesh_name),
        None,
    )
    binding = part_3d_id or (hotspot.get("mesh_name") if hotspot else mesh_name)
    page = manual_page if manual_page is not None else (hotspot.get("manual_page") if hotspot else None)
    return db.upsert_service_interval(
        device_id,
        task_name,
        interval_miles,
        interval_days,
        None,
        None,
        page,
        binding,
    )
