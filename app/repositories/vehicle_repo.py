"""Devices and their vehicle profiles."""

from __future__ import annotations

import json
from typing import Any

from app.repositories.base import _connect, _lock, _rows, _run, now


def create_device(
    name: str,
    kind: str = "vehicle",
    year: int | None = None,
    make: str | None = None,
    model: str | None = None,
    engine_code: str | None = None,
    notes: str = "",
    model3d_id: str | None = None,
    seed_tag: str | None = None,
) -> dict:
    if not model3d_id:
        model3d_id = {"home": "home_plumbing_hvac", "brake": "brake_suspension"}.get(kind, "inline4_engine")
    device_id = _run(
        """INSERT INTO devices (name, kind, year, make, model, engine_code, notes, model3d_id, seed_tag, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (name, kind, year, make, model, engine_code, notes, model3d_id, seed_tag, now()),
    )
    if kind == "vehicle":
        upsert_vehicle(device_id, {"year": year, "make": make, "model": model, "engine_code": engine_code})
    return get_device(device_id)


def list_devices() -> list[dict]:
    return _rows("SELECT * FROM devices ORDER BY id DESC")


def get_device(device_id: int) -> dict | None:
    rows = _rows("SELECT * FROM devices WHERE id = ?", (device_id,))
    return rows[0] if rows else None


def update_device(device_id: int, fields: dict[str, Any]) -> dict | None:
    allowed = {"name", "kind", "year", "make", "model", "engine_code", "notes", "model3d_id", "custom_model"}
    sets = []
    params: list[Any] = []
    for key, value in fields.items():
        if key in allowed:
            sets.append(f"{key} = ?")
            params.append(value)
    if sets:
        params.append(device_id)
        _run(f"UPDATE devices SET {', '.join(sets)} WHERE id = ?", tuple(params))
    return get_device(device_id)


def delete_device(device_id: int) -> list[int]:
    """Remove a device and every row that belongs to it. Returns the ids of its voice audio files."""
    with _lock:
        conn = _connect()
        try:
            audio_ids = [
                int(row["id"])
                for row in conn.execute("SELECT id FROM voice_audit_log WHERE device_id = ?", (device_id,))
            ]
            # Voice history has no foreign key, so it is removed by hand.
            conn.execute("DELETE FROM voice_audit_log WHERE device_id = ?", (device_id,))
            conn.execute("DELETE FROM chunks WHERE device_id = ?", (device_id,))
            conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))
            conn.commit()
            return audio_ids
        finally:
            conn.close()


def upsert_vehicle(device_id: int, profile: dict) -> dict:
    current = get_vehicle(device_id) or {}
    merged = {
        "year": profile.get("year", current.get("year")),
        "make": profile.get("make", current.get("make")),
        "model": profile.get("model", current.get("model")),
        "engine_code": profile.get("engine_code", current.get("engine_code")),
        "vin": profile.get("vin", current.get("vin")),
    }
    extra = profile.get("profile")
    if isinstance(extra, dict):
        base = current.get("profile") or {}
        base.update(extra)
    else:
        base = {k: v for k, v in profile.items() if k not in merged and k != "profile"}
        if current.get("profile"):
            kept = dict(current["profile"])
            kept.update(base)
            base = kept
    _run(
        """INSERT INTO vehicles (device_id, year, make, model, engine_code, vin, profile_json)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(device_id) DO UPDATE SET
             year=excluded.year, make=excluded.make, model=excluded.model,
             engine_code=excluded.engine_code, vin=excluded.vin, profile_json=excluded.profile_json""",
        (device_id, merged["year"], merged["make"], merged["model"], merged["engine_code"], merged["vin"], json.dumps(base)),
    )
    return get_vehicle(device_id)


def get_vehicle(device_id: int) -> dict | None:
    rows = _rows("SELECT * FROM vehicles WHERE device_id = ?", (device_id,))
    if not rows:
        return None
    row = rows[0]
    row["profile"] = json.loads(row.pop("profile_json") or "{}")
    return row
