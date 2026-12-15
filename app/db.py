"""Telemetry and Interface Module (T.I.M.) — SQLite schema and data access."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from app.config import settings

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'vehicle',
    year INTEGER,
    make TEXT,
    model TEXT,
    engine_code TEXT,
    notes TEXT DEFAULT '',
    model3d_id TEXT NOT NULL DEFAULT 'inline4_engine',
    custom_model TEXT,
    seed_tag TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS manuals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS manual_pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    manual_id INTEGER NOT NULL REFERENCES manuals(id) ON DELETE CASCADE,
    page_num INTEGER NOT NULL,
    text TEXT NOT NULL,
    UNIQUE(manual_id, page_num)
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    manual_id INTEGER,
    page_num INTEGER,
    text TEXT NOT NULL,
    embedding BLOB
);
CREATE TABLE IF NOT EXISTS specs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    value TEXT NOT NULL,
    unit TEXT,
    source_page INTEGER,
    manual_id INTEGER,
    part_number TEXT,
    verified INTEGER NOT NULL DEFAULT 0,
    mesh_name TEXT,
    UNIQUE(device_id, name)
);
CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL UNIQUE REFERENCES devices(id) ON DELETE CASCADE,
    year INTEGER,
    make TEXT,
    model TEXT,
    engine_code TEXT,
    vin TEXT,
    profile_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS maintenance_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    mesh_name TEXT,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telemetry_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    source_mode TEXT NOT NULL,
    summary_json TEXT DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS telemetry_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    captured_at TEXT NOT NULL,
    trigger_reason TEXT NOT NULL,
    dtcs_json TEXT NOT NULL,
    pids_ring_json TEXT NOT NULL,
    source_mode TEXT,
    ai_diagnosis_md TEXT
);
CREATE TABLE IF NOT EXISTS figures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    manual_id INTEGER NOT NULL REFERENCES manuals(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    page_index INTEGER NOT NULL,
    printed_page TEXT,
    crop_json TEXT NOT NULL DEFAULT '{"x": 0, "y": 0, "w": 1, "h": 1}',
    legend_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS voice_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER,
    timestamp TEXT NOT NULL,
    transcript TEXT NOT NULL,
    intent_type TEXT,
    action_json TEXT,
    response_text TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _rows(sql: str, params: tuple = ()) -> list[dict]:
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(sql, params)
            data = [dict(row) for row in cur.fetchall()]
            conn.commit()
            return data
        finally:
            conn.close()


def _run(sql: str, params: tuple = ()) -> int:
    with _lock:
        conn = _connect()
        try:
            cur = conn.execute(sql, params)
            conn.commit()
            return int(cur.lastrowid or 0)
        finally:
            conn.close()


def init_db() -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    settings.model_dir.mkdir(parents=True, exist_ok=True)
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = _connect()
        try:
            conn.executescript(SCHEMA)
            _add_missing_columns(conn)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.commit()
        finally:
            conn.close()


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    """Older databases keep their rows; new columns are added in place."""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(manuals)")}
    if "sha256" not in columns:
        conn.execute("ALTER TABLE manuals ADD COLUMN sha256 TEXT")
    snapshot_columns = {row["name"] for row in conn.execute("PRAGMA table_info(telemetry_snapshots)")}
    if "source_mode" not in snapshot_columns:
        conn.execute("ALTER TABLE telemetry_snapshots ADD COLUMN source_mode TEXT")
    device_columns = {row["name"] for row in conn.execute("PRAGMA table_info(devices)")}
    if "seed_tag" not in device_columns:
        conn.execute("ALTER TABLE devices ADD COLUMN seed_tag TEXT")


def reset_db() -> None:
    if settings.data_dir.exists():
        shutil.rmtree(settings.data_dir, ignore_errors=True)
    init_db()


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


def add_manual(device_id: int, filename: str, stored_name: str, page_count: int = 0, sha256: str | None = None) -> int:
    return _run(
        "INSERT INTO manuals (device_id, filename, stored_name, page_count, sha256, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (device_id, filename, stored_name, page_count, sha256, now()),
    )


def set_manual_file(manual_id: int, stored_name: str, page_count: int, sha256: str | None) -> None:
    _run(
        "UPDATE manuals SET stored_name = ?, page_count = ?, sha256 = ? WHERE id = ?",
        (stored_name, page_count, sha256, manual_id),
    )


def update_manual_pages(manual_id: int, page_count: int) -> None:
    _run("UPDATE manuals SET page_count = ? WHERE id = ?", (page_count, manual_id))


def delete_manual(manual_id: int) -> None:
    """Remove a manual with its pages, search chunks, and saved figures.

    Specs that used the manual keep their values, but lose the source page and
    show as unverified, so nothing the user typed or verified is lost.
    """
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                "UPDATE specs SET manual_id = NULL, source_page = NULL, verified = 0 WHERE manual_id = ?",
                (manual_id,),
            )
            conn.execute("DELETE FROM chunks WHERE manual_id = ?", (manual_id,))
            conn.execute("DELETE FROM manuals WHERE id = ?", (manual_id,))
            conn.commit()
        finally:
            conn.close()


def list_manuals(device_id: int) -> list[dict]:
    return _rows("SELECT * FROM manuals WHERE device_id = ? ORDER BY id", (device_id,))


def get_manual(manual_id: int) -> dict | None:
    rows = _rows("SELECT * FROM manuals WHERE id = ?", (manual_id,))
    return rows[0] if rows else None


def replace_pages(manual_id: int, pages: list[tuple[int, str]]) -> None:
    with _lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM manual_pages WHERE manual_id = ?", (manual_id,))
            conn.executemany(
                "INSERT INTO manual_pages (manual_id, page_num, text) VALUES (?, ?, ?)",
                [(manual_id, num, text) for num, text in pages],
            )
            conn.commit()
        finally:
            conn.close()


def get_page(manual_id: int, page_num: int) -> dict | None:
    rows = _rows("SELECT * FROM manual_pages WHERE manual_id = ? AND page_num = ?", (manual_id, page_num))
    return rows[0] if rows else None


def replace_chunks(device_id: int, manual_id: int, chunks: list[tuple[int, str, bytes]]) -> None:
    with _lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM chunks WHERE manual_id = ?", (manual_id,))
            conn.executemany(
                "INSERT INTO chunks (device_id, manual_id, page_num, text, embedding) VALUES (?, ?, ?, ?, ?)",
                [(device_id, manual_id, num, text, emb) for num, text, emb in chunks],
            )
            conn.commit()
        finally:
            conn.close()


def list_chunks(device_id: int) -> list[dict]:
    rows = _rows(
        "SELECT id, device_id, manual_id, page_num, text, embedding FROM chunks WHERE device_id = ?",
        (device_id,),
    )
    return rows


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


def create_session(device_id: int, source_mode: str, summary: dict | None = None) -> int:
    return _run(
        "INSERT INTO telemetry_sessions (device_id, started_at, source_mode, summary_json) VALUES (?, ?, ?, ?)",
        (device_id, now(), source_mode, json.dumps(summary or {})),
    )


def end_session(session_id: int, summary: dict) -> None:
    _run(
        "UPDATE telemetry_sessions SET ended_at = ?, summary_json = ? WHERE id = ?",
        (now(), json.dumps(summary), session_id),
    )


def list_sessions(device_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM telemetry_sessions WHERE device_id = ? ORDER BY id DESC", (device_id,))
    for row in rows:
        row["summary"] = json.loads(row.pop("summary_json") or "{}")
    return rows


def add_snapshot(
    device_id: int,
    session_id: int | None,
    trigger_reason: str,
    dtcs: list,
    ring: list,
    diagnosis_md: str,
    source_mode: str | None = None,
) -> int:
    return _run(
        """INSERT INTO telemetry_snapshots
           (session_id, device_id, captured_at, trigger_reason, dtcs_json, pids_ring_json, source_mode, ai_diagnosis_md)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (session_id, device_id, now(), trigger_reason, json.dumps(dtcs), json.dumps(ring), source_mode, diagnosis_md),
    )


def list_snapshots(device_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM telemetry_snapshots WHERE device_id = ? ORDER BY id DESC", (device_id,))
    for row in rows:
        row["dtcs"] = json.loads(row["dtcs_json"])
        row["pids_ring"] = json.loads(row["pids_ring_json"])
    return rows


DEFAULT_CROP = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}


def _clean_crop(crop: dict | None) -> dict:
    """Crop is a fraction of the page, so it survives any zoom or screen size."""
    source = crop or {}
    try:
        x = float(source.get("x", 0.0))
        y = float(source.get("y", 0.0))
        w = float(source.get("w", 1.0))
        h = float(source.get("h", 1.0))
    except (TypeError, ValueError):
        return dict(DEFAULT_CROP)
    x = max(0.0, min(1.0, x))
    y = max(0.0, min(1.0, y))
    w = max(0.001, min(1.0 - x, w))
    h = max(0.001, min(1.0 - y, h))
    return {"x": round(x, 5), "y": round(y, 5), "w": round(w, 5), "h": round(h, 5)}


def _clean_legend(legend: list | None) -> list[dict]:
    entries: list[dict] = []
    for item in legend or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        entry = str(item.get("entry") or "").strip()
        part_number = str(item.get("part_number") or "").strip()
        if not (label or entry or part_number):
            continue
        entries.append({"label": label, "entry": entry, "part_number": part_number})
    return entries


def _figure_row(row: dict) -> dict:
    row["crop"] = json.loads(row.pop("crop_json") or "{}") or dict(DEFAULT_CROP)
    row["legend"] = json.loads(row.pop("legend_json") or "[]")
    return row


def add_figure(
    device_id: int,
    manual_id: int,
    title: str,
    page_index: int,
    printed_page: str | None = None,
    crop: dict | None = None,
    legend: list | None = None,
    notes: str = "",
) -> dict:
    stamp = now()
    figure_id = _run(
        """INSERT INTO figures
           (device_id, manual_id, title, page_index, printed_page, crop_json, legend_json, notes, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            device_id,
            manual_id,
            title.strip() or "Diagram",
            max(0, int(page_index)),
            (printed_page or "").strip() or None,
            json.dumps(_clean_crop(crop)),
            json.dumps(_clean_legend(legend)),
            notes or "",
            stamp,
            stamp,
        ),
    )
    return get_figure(figure_id)


def list_figures(device_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM figures WHERE device_id = ? ORDER BY id DESC", (device_id,))
    return [_figure_row(row) for row in rows]


def get_figure(figure_id: int) -> dict | None:
    rows = _rows("SELECT * FROM figures WHERE id = ?", (figure_id,))
    return _figure_row(rows[0]) if rows else None


def update_figure(figure_id: int, fields: dict) -> dict | None:
    sets: list[str] = []
    params: list[Any] = []
    if "title" in fields and fields["title"] is not None:
        sets.append("title = ?")
        params.append(str(fields["title"]).strip() or "Diagram")
    if "page_index" in fields and fields["page_index"] is not None:
        sets.append("page_index = ?")
        params.append(max(0, int(fields["page_index"])))
    if "printed_page" in fields:
        sets.append("printed_page = ?")
        params.append((str(fields["printed_page"]).strip() or None) if fields["printed_page"] is not None else None)
    if "crop" in fields and fields["crop"] is not None:
        sets.append("crop_json = ?")
        params.append(json.dumps(_clean_crop(fields["crop"])))
    if "legend" in fields and fields["legend"] is not None:
        sets.append("legend_json = ?")
        params.append(json.dumps(_clean_legend(fields["legend"])))
    if "notes" in fields and fields["notes"] is not None:
        sets.append("notes = ?")
        params.append(str(fields["notes"]))
    if sets:
        sets.append("updated_at = ?")
        params.append(now())
        params.append(figure_id)
        _run(f"UPDATE figures SET {', '.join(sets)} WHERE id = ?", tuple(params))
    return get_figure(figure_id)


def delete_figure(figure_id: int) -> None:
    _run("DELETE FROM figures WHERE id = ?", (figure_id,))


def clamp_figures(device_id: int, manual_id: int, page_count: int) -> int:
    """A shorter replacement PDF moves saved figures back inside the file."""
    if page_count <= 0:
        return 0
    rows = _rows(
        "SELECT id FROM figures WHERE device_id = ? AND manual_id = ? AND page_index >= ?",
        (device_id, manual_id, page_count),
    )
    for row in rows:
        _run("UPDATE figures SET page_index = ?, updated_at = ? WHERE id = ?", (page_count - 1, now(), row["id"]))
    return len(rows)


def add_voice_log(device_id: int | None, transcript: str, intent_type: str, action: dict, response_text: str) -> int:
    return _run(
        """INSERT INTO voice_audit_log (device_id, timestamp, transcript, intent_type, action_json, response_text)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (device_id, now(), transcript, intent_type, json.dumps(action), response_text),
    )


def list_voice_log(device_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM voice_audit_log WHERE device_id = ? ORDER BY id DESC LIMIT 50", (device_id,))
    for row in rows:
        row["action"] = json.loads(row.pop("action_json") or "{}")
    return rows


def get_voice_log(audit_id: int) -> dict | None:
    rows = _rows("SELECT * FROM voice_audit_log WHERE id = ?", (audit_id,))
    if not rows:
        return None
    row = rows[0]
    row["action"] = json.loads(row.pop("action_json") or "{}")
    return row


def set_setting(key: str, value: str) -> None:
    _run(
        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def all_settings() -> dict[str, str]:
    rows = _rows("SELECT key, value FROM settings")
    return {row["key"]: row["value"] for row in rows}
