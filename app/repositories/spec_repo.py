"""Vehicle specs and maintenance notes."""

from __future__ import annotations

from app.repositories.base import _rows, _run, now


def upsert_spec(
    device_id: int,
    name: str,
    value: str,
    unit: str | None = None,
    source_page: int | None = None,
    manual_id: int | None = None,
    part_number: str | None = None,
    verified: int = 0,
    mesh_name: str | None = None,
) -> None:
    _run(
        """INSERT INTO specs (device_id, name, value, unit, source_page, manual_id, part_number, verified, mesh_name)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(device_id, name) DO UPDATE SET
             value=excluded.value,
             unit=excluded.unit,
             source_page=COALESCE(excluded.source_page, specs.source_page),
             manual_id=COALESCE(excluded.manual_id, specs.manual_id),
             part_number=COALESCE(excluded.part_number, specs.part_number),
             verified=CASE WHEN specs.verified = 1 AND excluded.verified = 0 THEN 1 ELSE excluded.verified END,
             mesh_name=COALESCE(excluded.mesh_name, specs.mesh_name)""",
        (device_id, name, value, unit, source_page, manual_id, part_number, verified, mesh_name),
    )


def list_specs(device_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM specs WHERE device_id = ? ORDER BY name", (device_id,))
    for row in rows:
        row["verified"] = bool(row["verified"])
    return rows


def get_spec(spec_id: int) -> dict | None:
    rows = _rows("SELECT * FROM specs WHERE id = ?", (spec_id,))
    if not rows:
        return None
    rows[0]["verified"] = bool(rows[0]["verified"])
    return rows[0]


def verify_spec(spec_id: int, verified: bool = True) -> dict | None:
    _run("UPDATE specs SET verified = ? WHERE id = ?", (1 if verified else 0, spec_id))
    return get_spec(spec_id)


def add_maintenance(device_id: int, note: str, mesh_name: str | None = None) -> dict:
    row_id = _run(
        "INSERT INTO maintenance_logs (device_id, mesh_name, note, created_at) VALUES (?, ?, ?, ?)",
        (device_id, mesh_name, note, now()),
    )
    rows = _rows("SELECT * FROM maintenance_logs WHERE id = ?", (row_id,))
    return rows[0]


def list_maintenance(device_id: int, mesh_name: str | None = None) -> list[dict]:
    if mesh_name:
        return _rows(
            "SELECT * FROM maintenance_logs WHERE device_id = ? AND mesh_name = ? ORDER BY id DESC",
            (device_id, mesh_name),
        )
    return _rows("SELECT * FROM maintenance_logs WHERE device_id = ? ORDER BY id DESC", (device_id,))
