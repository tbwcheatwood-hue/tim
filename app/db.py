"""Telemetry and Interface Module (T.I.M.) — SQLite schema and data access.

The schema is small enough that plain SQL stays easier to read and debug than
an ORM. Every migration is additive and idempotent: an existing installation
keeps its data and gains the new tables/columns on the next start.

Vehicle identity: T.I.M. stores one vehicle per device, so every ``vehicle_id``
column in this file holds that device's id.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from app.config import settings

# Re-entrant: init_db() runs the migration while holding the lock, and the
# migration probes FTS5 through the same helpers.
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'vehicle',
    year INTEGER,
    make TEXT,
    model TEXT,
    engine_code TEXT,
    nickname TEXT,
    fuel_type TEXT,
    notes TEXT DEFAULT '',
    model3d_id TEXT NOT NULL DEFAULT 'inline4_engine',
    custom_model TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS manuals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
-- Page text is the source of truth for BM25 search: body_text feeds the FTS5
-- index, section_heading keeps the detected heading path for citations.
CREATE TABLE IF NOT EXISTS manual_pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    manual_id INTEGER NOT NULL REFERENCES manuals(id) ON DELETE CASCADE,
    vehicle_id INTEGER,
    page_num INTEGER NOT NULL,
    section_heading TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    body_text TEXT NOT NULL DEFAULT '',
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
    profile_json TEXT NOT NULL DEFAULT '{}',
    -- Ingested CAD assembly for this vehicle. The path is relative to the
    -- model directory; the meta JSON keeps the original name, size and hash.
    model_3d_path TEXT,
    model_3d_meta_json TEXT NOT NULL DEFAULT '{}'
);
-- Work history. The original free-text note survives (older callers write it);
-- the structured columns drive the ledger UI, photo attachments and cost totals.
CREATE TABLE IF NOT EXISTS maintenance_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    mesh_name TEXT,
    note TEXT NOT NULL DEFAULT '',
    service_date TEXT NOT NULL DEFAULT '',
    mileage INTEGER,
    category TEXT NOT NULL DEFAULT '',
    work_performed TEXT NOT NULL DEFAULT '',
    parts_json TEXT NOT NULL DEFAULT '[]',
    cost REAL,
    notes TEXT NOT NULL DEFAULT '',
    photo_path TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telemetry_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    source_mode TEXT NOT NULL,
    summary_json TEXT DEFAULT '{}',
    notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS telemetry_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES telemetry_sessions(id) ON DELETE CASCADE,
    ts REAL NOT NULL,
    pid TEXT NOT NULL,
    value REAL,
    unit TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS dtc_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER REFERENCES telemetry_sessions(id) ON DELETE CASCADE,
    vehicle_id INTEGER NOT NULL,
    code TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    freeze_frame_json TEXT NOT NULL DEFAULT '{}',
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS telemetry_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    captured_at TEXT NOT NULL,
    trigger_reason TEXT NOT NULL,
    dtcs_json TEXT NOT NULL,
    pids_ring_json TEXT NOT NULL,
    ai_diagnosis_md TEXT
);
CREATE TABLE IF NOT EXISTS part_hotspots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    model_id TEXT NOT NULL,
    mesh_name TEXT NOT NULL,
    display_name TEXT NOT NULL,
    subsystem TEXT,
    spec_query TEXT,
    manual_page INTEGER,
    part_number TEXT,
    service_interval TEXT,
    dtc_codes_json TEXT DEFAULT '[]',
    UNIQUE(device_id, model_id, mesh_name)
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
-- Structured spec sheet distinct from the free-text extraction rows in
-- `specs`: one row per component/property with a stable manual page and an
-- optional 3D part binding, so the UI can jump straight to the evidence.
CREATE TABLE IF NOT EXISTS vehicle_specs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL,
    category TEXT NOT NULL DEFAULT 'other',
    spec_key TEXT NOT NULL,
    spec_value TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT '',
    manual_page INTEGER,
    manual_id INTEGER,
    part_3d_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(vehicle_id, category, spec_key)
);
CREATE TABLE IF NOT EXISTS service_intervals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL,
    task_name TEXT NOT NULL,
    interval_miles INTEGER,
    interval_days INTEGER,
    last_mileage INTEGER,
    last_date TEXT,
    manual_page INTEGER,
    part_3d_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(vehicle_id, task_name)
);
CREATE TABLE IF NOT EXISTS manual_pins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vehicle_id INTEGER NOT NULL,
    manual_id INTEGER NOT NULL,
    page_num INTEGER NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(vehicle_id, manual_id, page_num)
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- A baseline fuel map is immutable: cells are written once at import and never
-- updated. Edits live in tune_revisions, which are copies.
CREATE TABLE IF NOT EXISTS module_scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    provider_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    filename TEXT NOT NULL,
    rows INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL,
    source_sha TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tune_maps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    format TEXT NOT NULL,
    calibration_id TEXT NOT NULL,
    ecu TEXT NOT NULL DEFAULT '',
    units TEXT NOT NULL,
    value_name TEXT NOT NULL DEFAULT '',
    rpm_bins TEXT NOT NULL,
    load_bins TEXT NOT NULL,
    cells TEXT NOT NULL,
    limits_json TEXT NOT NULL DEFAULT '{}',
    definition_json TEXT NOT NULL DEFAULT '{}',
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tune_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    map_id INTEGER NOT NULL REFERENCES tune_maps(id) ON DELETE CASCADE,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    rows INTEGER NOT NULL DEFAULT 0,
    samples_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tune_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    map_id INTEGER NOT NULL REFERENCES tune_maps(id) ON DELETE CASCADE,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    label TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'draft',
    cells TEXT NOT NULL,
    decisions_json TEXT NOT NULL DEFAULT '{}',
    history_json TEXT NOT NULL DEFAULT '[]',
    analysis_json TEXT NOT NULL DEFAULT '{}',
    ai_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

# Indexes are a separate script because some of them sit on columns that an
# older database only gains in _migrate(); building them before the column
# exists would abort the whole start-up. init_db() runs this on every launch, so
# a live installation picks the new indexes up without a rebuild.
INDEXES = """
CREATE INDEX IF NOT EXISTS idx_manual_pages_vehicle ON manual_pages(vehicle_id);
CREATE INDEX IF NOT EXISTS idx_maintenance_device ON maintenance_logs(device_id);
CREATE INDEX IF NOT EXISTS idx_telemetry_samples_session ON telemetry_samples(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_dtc_events_vehicle ON dtc_events(vehicle_id, ts);
CREATE INDEX IF NOT EXISTS idx_vehicle_specs_vehicle ON vehicle_specs(vehicle_id);
CREATE INDEX IF NOT EXISTS idx_telemetry_sessions_device ON telemetry_sessions(device_id);
CREATE INDEX IF NOT EXISTS idx_chunks_device ON chunks(device_id, manual_id);
CREATE INDEX IF NOT EXISTS idx_module_scans_device ON module_scans(device_id, id);
CREATE INDEX IF NOT EXISTS idx_captures_device ON captures(device_id, id);
CREATE INDEX IF NOT EXISTS idx_tune_maps_device ON tune_maps(device_id);
CREATE INDEX IF NOT EXISTS idx_tune_logs_map ON tune_logs(map_id);
CREATE INDEX IF NOT EXISTS idx_tune_revisions_map ON tune_revisions(map_id);
CREATE INDEX IF NOT EXISTS idx_voice_log_device ON voice_audit_log(device_id, id);
CREATE INDEX IF NOT EXISTS idx_dtc_events_session ON dtc_events(session_id);
CREATE INDEX IF NOT EXISTS idx_snapshots_device ON telemetry_snapshots(device_id);
CREATE INDEX IF NOT EXISTS idx_manual_pins_vehicle ON manual_pins(vehicle_id);
"""

FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS manual_pages_fts USING fts5(
    section_heading,
    body_text,
    content='manual_pages',
    content_rowid='id',
    tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS manual_pages_ai AFTER INSERT ON manual_pages BEGIN
    INSERT INTO manual_pages_fts(rowid, section_heading, body_text)
    VALUES (new.id, new.section_heading, new.body_text);
END;
CREATE TRIGGER IF NOT EXISTS manual_pages_ad AFTER DELETE ON manual_pages BEGIN
    INSERT INTO manual_pages_fts(manual_pages_fts, rowid, section_heading, body_text)
    VALUES ('delete', old.id, old.section_heading, old.body_text);
END;
CREATE TRIGGER IF NOT EXISTS manual_pages_au AFTER UPDATE ON manual_pages BEGIN
    INSERT INTO manual_pages_fts(manual_pages_fts, rowid, section_heading, body_text)
    VALUES ('delete', old.id, old.section_heading, old.body_text);
    INSERT INTO manual_pages_fts(rowid, section_heading, body_text)
    VALUES (new.id, new.section_heading, new.body_text);
END;
"""

UNIT_BY_PID: dict[str, str] = {
    "rpm": "rpm",
    "coolant_temp_c": "C",
    "intake_temp_c": "C",
    "stft_b1": "%",
    "ltft_b1": "%",
    "o2_b1s1_v": "V",
    "o2_b1s2_v": "V",
    "maf_gs": "g/s",
    "timing_advance_deg": "deg",
    "throttle_pct": "%",
    "load_pct": "%",
    "battery_v": "V",
    "vehicle_speed_kph": "km/h",
    "misfire_count": "count",
}

_fts_state: dict[str, bool] = {}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_field(raw: str | None, fallback):
    """Reads one JSON column. A damaged row returns ``fallback``, never a 500."""
    try:
        value = json.loads(raw) if raw else fallback
    except (TypeError, ValueError):
        return fallback
    if value is None:
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


def _connect() -> sqlite3.Connection:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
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


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def init_db() -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    settings.model_dir.mkdir(parents=True, exist_ok=True)
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = _connect()
        try:
            conn.executescript(SCHEMA)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.commit()
            _migrate(conn)
            conn.executescript(INDEXES)
            conn.commit()
        finally:
            conn.close()


def _migrate(conn: sqlite3.Connection) -> None:
    """Additive, idempotent upgrades for databases created by an older build."""
    device_cols = _columns(conn, "devices")
    for column in ("nickname", "fuel_type"):
        if column not in device_cols:
            conn.execute(f"ALTER TABLE devices ADD COLUMN {column} TEXT")

    page_cols = _columns(conn, "manual_pages")
    for column, ddl in (
        ("vehicle_id", "INTEGER"),
        ("section_heading", "TEXT NOT NULL DEFAULT ''"),
        ("body_text", "TEXT NOT NULL DEFAULT ''"),
    ):
        if column not in page_cols:
            conn.execute(f"ALTER TABLE manual_pages ADD COLUMN {column} {ddl}")

    maintenance_cols = _columns(conn, "maintenance_logs")
    for column, ddl in (
        ("service_date", "TEXT NOT NULL DEFAULT ''"),
        ("mileage", "INTEGER"),
        ("category", "TEXT NOT NULL DEFAULT ''"),
        ("work_performed", "TEXT NOT NULL DEFAULT ''"),
        ("parts_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("cost", "REAL"),
        ("notes", "TEXT NOT NULL DEFAULT ''"),
        ("photo_path", "TEXT"),
    ):
        if column not in maintenance_cols:
            conn.execute(f"ALTER TABLE maintenance_logs ADD COLUMN {column} {ddl}")

    session_cols = _columns(conn, "telemetry_sessions")
    if "notes" not in session_cols:
        conn.execute("ALTER TABLE telemetry_sessions ADD COLUMN notes TEXT NOT NULL DEFAULT ''")

    vehicle_cols = _columns(conn, "vehicles")
    for column, ddl in (
        ("model_3d_path", "TEXT"),
        ("model_3d_meta_json", "TEXT NOT NULL DEFAULT '{}'"),
    ):
        if column not in vehicle_cols:
            conn.execute(f"ALTER TABLE vehicles ADD COLUMN {column} {ddl}")

    capture_cols = _columns(conn, "captures")
    for column, ddl in (
        ("source_sha", "TEXT NOT NULL DEFAULT ''"),
        ("label", "TEXT NOT NULL DEFAULT ''"),
        ("note", "TEXT NOT NULL DEFAULT ''"),
    ):
        if column not in capture_cols:
            conn.execute(f"ALTER TABLE captures ADD COLUMN {column} {ddl}")

    spec_cols = _columns(conn, "vehicle_specs")
    if spec_cols and "manual_id" not in spec_cols:
        conn.execute("ALTER TABLE vehicle_specs ADD COLUMN manual_id INTEGER")

    # Existing pages predate body_text/vehicle_id: copy the legacy text column
    # across and resolve the owning vehicle from its manual.
    conn.execute(
        "UPDATE manual_pages SET body_text = text WHERE body_text = '' AND text <> ''"
    )
    conn.execute(
        """UPDATE manual_pages SET vehicle_id = (
               SELECT device_id FROM manuals WHERE manuals.id = manual_pages.manual_id
           )
           WHERE vehicle_id IS NULL"""
    )

    if not has_fts5():
        return
    try:
        existed = bool(
            conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='manual_pages_fts'"
            ).fetchone()
        )
        before = 0
        if existed:
            before = int(conn.execute("SELECT COUNT(*) FROM manual_pages_fts").fetchone()[0])
        conn.executescript(FTS_SCHEMA)
        pages = int(conn.execute("SELECT COUNT(*) FROM manual_pages").fetchone()[0])
        after = int(conn.execute("SELECT COUNT(*) FROM manual_pages_fts").fetchone()[0])
        if pages != after or (not existed and pages):
            conn.execute("INSERT INTO manual_pages_fts(manual_pages_fts) VALUES('rebuild')")
        del before
    except sqlite3.Error:
        _fts_state["available"] = False


def has_fts5() -> bool:
    """True when this SQLite build can serve the porter/unicode61 FTS5 index."""
    if "available" in _fts_state:
        return _fts_state["available"]
    # Probe a throwaway in-memory database, never the live file: init_db()
    # calls this while its own connection holds an uncommitted transaction,
    # and a second connection would block on that write lock.
    try:
        probe = sqlite3.connect(":memory:")
        try:
            probe.execute("CREATE VIRTUAL TABLE fts_probe USING fts5(x)")
            probe.execute("DROP TABLE fts_probe")
            _fts_state["available"] = True
        finally:
            probe.close()
    except sqlite3.Error:
        _fts_state["available"] = False
    return _fts_state["available"]


def reset_db() -> None:
    if settings.data_dir.exists():
        shutil.rmtree(settings.data_dir, ignore_errors=True)
    _fts_state.pop("available", None)
    init_db()


# ------------------------------------------------------------------ devices ----

def create_device(
    name: str,
    kind: str = "vehicle",
    year: int | None = None,
    make: str | None = None,
    model: str | None = None,
    engine_code: str | None = None,
    notes: str = "",
    model3d_id: str | None = None,
    nickname: str | None = None,
    fuel_type: str | None = None,
) -> dict:
    if not model3d_id:
        model3d_id = {"home": "home_plumbing_hvac", "brake": "brake_suspension"}.get(kind, "inline4_engine")
    device_id = _run(
        """INSERT INTO devices (name, kind, year, make, model, engine_code, nickname, fuel_type, notes, model3d_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (name, kind, year, make, model, engine_code, nickname, fuel_type, notes, model3d_id, now()),
    )
    from app.services.vehicle import seed_default_hotspots

    seed_default_hotspots(device_id, model3d_id)
    if kind == "vehicle":
        upsert_vehicle(device_id, {"year": year, "make": make, "model": model, "engine_code": engine_code})
    return get_device(device_id)


def list_devices() -> list[dict]:
    return _rows("SELECT * FROM devices ORDER BY id DESC")


def get_device(device_id: int) -> dict | None:
    rows = _rows("SELECT * FROM devices WHERE id = ?", (device_id,))
    return rows[0] if rows else None


def update_device(device_id: int, fields: dict[str, Any]) -> dict | None:
    allowed = {
        "name", "kind", "year", "make", "model", "engine_code", "nickname",
        "fuel_type", "notes", "model3d_id", "custom_model",
    }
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


def delete_device(device_id: int) -> None:
    _run("DELETE FROM devices WHERE id = ?", (device_id,))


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
    row["profile"] = _json_field(row.pop("profile_json"), {})
    row["model_meta"] = _json_field(row.pop("model_3d_meta_json", None), {})
    return row


# ------------------------------------------------------------- 3D model ----

def set_vehicle_model(device_id: int, path: str, meta: dict | None = None) -> dict:
    """Records the ingested CAD assembly for one vehicle.

    The row is created when the vehicle has no profile yet, so an upload never
    fails on a device that was only just added.
    """
    payload = json.dumps(meta or {})
    _run(
        """INSERT INTO vehicles (device_id, model_3d_path, model_3d_meta_json)
           VALUES (?, ?, ?)
           ON CONFLICT(device_id) DO UPDATE SET
             model_3d_path=excluded.model_3d_path,
             model_3d_meta_json=excluded.model_3d_meta_json""",
        (int(device_id), path, payload),
    )
    return get_vehicle_model(device_id) or {}


def get_vehicle_model(device_id: int) -> dict | None:
    """Stored model path and metadata, or ``None`` when the vehicle has none."""
    rows = _rows(
        "SELECT model_3d_path, model_3d_meta_json FROM vehicles WHERE device_id = ?",
        (int(device_id),),
    )
    if not rows:
        return None
    path = rows[0].get("model_3d_path")
    if not path:
        return None
    meta = _json_field(rows[0].get("model_3d_meta_json"), {})
    return {"path": path, "meta": meta}


def clear_vehicle_model(device_id: int) -> None:
    _run(
        """UPDATE vehicles SET model_3d_path = NULL, model_3d_meta_json = '{}'
           WHERE device_id = ?""",
        (int(device_id),),
    )


# ------------------------------------------------------------------ manuals ----

def add_manual(device_id: int, filename: str, stored_name: str, page_count: int = 0) -> int:
    return _run(
        "INSERT INTO manuals (device_id, filename, stored_name, page_count, created_at) VALUES (?, ?, ?, ?, ?)",
        (device_id, filename, stored_name, page_count, now()),
    )


def update_manual_pages(manual_id: int, page_count: int) -> None:
    _run("UPDATE manuals SET page_count = ? WHERE id = ?", (page_count, manual_id))


def delete_manual(manual_id: int) -> None:
    """Removes one manual row; the cascade clears its pages and FTS entries."""
    _run("DELETE FROM manuals WHERE id = ?", (manual_id,))


def list_manuals(device_id: int) -> list[dict]:
    return _rows("SELECT * FROM manuals WHERE device_id = ? ORDER BY id", (device_id,))


def get_manual(manual_id: int) -> dict | None:
    rows = _rows("SELECT * FROM manuals WHERE id = ?", (manual_id,))
    return rows[0] if rows else None


def replace_pages(manual_id: int, pages: list) -> None:
    """Replaces the stored pages of one manual.

    ``pages`` accepts ``(page_num, text)`` tuples, ``(page_num, text,
    section_heading)`` triples, or dicts with those keys, so the ingest path can
    attach a detected heading without any other caller changing.
    """
    manual = get_manual(manual_id) or {}
    vehicle_id = manual.get("device_id")
    prepared: list[tuple[int, int | None, str, str, str]] = []
    for page in pages:
        if isinstance(page, dict):
            number = int(page.get("page_num") or page.get("number") or 0)
            text = page.get("text") or page.get("body_text") or ""
            heading = page.get("section_heading") or ""
        elif isinstance(page, (list, tuple)) and len(page) >= 3:
            number, text, heading = int(page[0]), page[1] or "", page[2] or ""
        else:
            number, text = int(page[0]), page[1] or ""
            heading = ""
        prepared.append((manual_id, vehicle_id, number, str(heading), str(text)))
    with _lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM manual_pages WHERE manual_id = ?", (manual_id,))
            conn.executemany(
                """INSERT INTO manual_pages
                   (manual_id, vehicle_id, page_num, section_heading, text, body_text)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [(mid, vid, num, head, body, body) for mid, vid, num, head, body in prepared],
            )
            conn.commit()
        finally:
            conn.close()


def get_page(manual_id: int, page_num: int) -> dict | None:
    rows = _rows("SELECT * FROM manual_pages WHERE manual_id = ? AND page_num = ?", (manual_id, page_num))
    return rows[0] if rows else None


def list_pages(device_id: int) -> list[dict]:
    return _rows(
        """SELECT manual_pages.id, manual_pages.manual_id, manual_pages.vehicle_id,
                  manual_pages.page_num, manual_pages.section_heading, manual_pages.body_text
           FROM manual_pages JOIN manuals ON manuals.id = manual_pages.manual_id
           WHERE manuals.device_id = ? ORDER BY manual_pages.manual_id, manual_pages.page_num""",
        (device_id,),
    )


def _fts_query(query: str) -> str:
    tokens = [token for token in "".join(
        char.lower() if char.isalnum() else " " for char in query
    ).split() if token]
    if not tokens:
        return ""
    return " ".join(f'"{token}"*' for token in tokens[:16])


def search_pages_fts(device_id: int, query: str, limit: int = 10) -> list[dict]:
    """BM25 page hits scoped to one vehicle. Empty when FTS5 is unavailable."""
    match = _fts_query(query)
    if not match or not has_fts5():
        return []
    sql = """
        SELECT manual_pages.id AS page_id,
               manual_pages.manual_id,
               manual_pages.page_num,
               manual_pages.section_heading,
               snippet(manual_pages_fts, 1, '<mark>', '</mark>', '...', 24) AS snippet,
               bm25(manual_pages_fts) AS bm25
        FROM manual_pages_fts
        JOIN manual_pages ON manual_pages.id = manual_pages_fts.rowid
        WHERE manual_pages_fts MATCH ? AND manual_pages.vehicle_id = ?
        ORDER BY bm25 LIMIT ?
    """
    try:
        rows = _rows(sql, (match, device_id, max(1, limit)))
    except sqlite3.Error:
        return []
    for row in rows:
        row["score"] = round(-float(row.pop("bm25") or 0.0), 4)
        row["snippet"] = (row.get("snippet") or "").replace("\n", " ")
    return rows


def search_pages_like(device_id: int, query: str, limit: int = 10) -> list[dict]:
    """Fallback used when the SQLite build has no FTS5 module."""
    tokens = [token for token in query.lower().split() if token]
    if not tokens:
        return []
    clause = " AND ".join("(lower(body_text) LIKE ? OR lower(section_heading) LIKE ?)" for _ in tokens)
    params: list[Any] = []
    for token in tokens:
        params.extend([f"%{token}%", f"%{token}%"])
    params.extend([device_id, max(1, limit)])
    rows = _rows(
        f"""SELECT id AS page_id, manual_id, page_num, section_heading,
                   substr(body_text, 1, 240) AS snippet, 0.0 AS score
            FROM manual_pages
            WHERE {clause} AND vehicle_id = ? LIMIT ?""",
        tuple(params),
    )
    return rows


def rebuild_manual_fts() -> int:
    """Re-indexes every stored page. Returns the indexed page count."""
    if not has_fts5():
        return 0
    with _lock:
        conn = _connect()
        try:
            conn.execute("INSERT INTO manual_pages_fts(manual_pages_fts) VALUES('rebuild')")
            conn.commit()
            return int(conn.execute("SELECT COUNT(*) FROM manual_pages_fts").fetchone()[0])
        finally:
            conn.close()


# ------------------------------------------------------------- manual pins ----

def add_manual_pin(vehicle_id: int, manual_id: int, page_num: int, label: str = "") -> dict:
    _run(
        """INSERT INTO manual_pins (vehicle_id, manual_id, page_num, label, created_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(vehicle_id, manual_id, page_num) DO UPDATE SET label = excluded.label""",
        (vehicle_id, manual_id, page_num, label, now()),
    )
    rows = _rows(
        "SELECT * FROM manual_pins WHERE vehicle_id = ? AND manual_id = ? AND page_num = ?",
        (vehicle_id, manual_id, page_num),
    )
    return rows[0]


def list_manual_pins(vehicle_id: int) -> list[dict]:
    return _rows(
        """SELECT manual_pins.*, manuals.filename
           FROM manual_pins LEFT JOIN manuals ON manuals.id = manual_pins.manual_id
           WHERE manual_pins.vehicle_id = ? ORDER BY manual_pins.page_num""",
        (vehicle_id,),
    )


def delete_manual_pin(pin_id: int) -> None:
    _run("DELETE FROM manual_pins WHERE id = ?", (pin_id,))


# ------------------------------------------------------------------- chunks ----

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


# -------------------------------------------------------------------- specs ----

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


# ----------------------------------------------------------- vehicle specs ----

def upsert_vehicle_spec(
    vehicle_id: int,
    category: str,
    spec_key: str,
    spec_value: str,
    unit: str = "",
    manual_page: int | None = None,
    part_3d_id: str | None = None,
    manual_id: int | None = None,
) -> dict:
    _run(
        """INSERT INTO vehicle_specs
           (vehicle_id, category, spec_key, spec_value, unit, manual_page, part_3d_id, manual_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(vehicle_id, category, spec_key) DO UPDATE SET
             spec_value=excluded.spec_value,
             unit=excluded.unit,
             manual_page=COALESCE(excluded.manual_page, vehicle_specs.manual_page),
             part_3d_id=COALESCE(excluded.part_3d_id, vehicle_specs.part_3d_id),
             manual_id=COALESCE(excluded.manual_id, vehicle_specs.manual_id)""",
        (vehicle_id, category, spec_key, spec_value, unit, manual_page, part_3d_id, manual_id, now()),
    )
    rows = _rows(
        "SELECT * FROM vehicle_specs WHERE vehicle_id = ? AND category = ? AND spec_key = ?",
        (vehicle_id, category, spec_key),
    )
    return rows[0]


def list_vehicle_specs(vehicle_id: int, category: str | None = None, query: str = "") -> list[dict]:
    sql = "SELECT * FROM vehicle_specs WHERE vehicle_id = ?"
    params: list[Any] = [vehicle_id]
    if category:
        sql += " AND category = ?"
        params.append(category)
    if query:
        sql += " AND (lower(spec_key) LIKE ? OR lower(spec_value) LIKE ?)"
        needle = f"%{query.lower()}%"
        params.extend([needle, needle])
    sql += " ORDER BY category, spec_key"
    return _rows(sql, tuple(params))


def get_vehicle_spec(spec_id: int) -> dict | None:
    rows = _rows("SELECT * FROM vehicle_specs WHERE id = ?", (spec_id,))
    return rows[0] if rows else None


def delete_vehicle_spec(spec_id: int) -> None:
    _run("DELETE FROM vehicle_specs WHERE id = ?", (spec_id,))


# ---------------------------------------------------------- service intervals ----

def upsert_service_interval(
    vehicle_id: int,
    task_name: str,
    interval_miles: int | None = None,
    interval_days: int | None = None,
    last_mileage: int | None = None,
    last_date: str | None = None,
    manual_page: int | None = None,
    part_3d_id: str | None = None,
) -> dict:
    _run(
        """INSERT INTO service_intervals
           (vehicle_id, task_name, interval_miles, interval_days, last_mileage, last_date,
            manual_page, part_3d_id, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(vehicle_id, task_name) DO UPDATE SET
             interval_miles=COALESCE(excluded.interval_miles, service_intervals.interval_miles),
             interval_days=COALESCE(excluded.interval_days, service_intervals.interval_days),
             last_mileage=COALESCE(excluded.last_mileage, service_intervals.last_mileage),
             last_date=COALESCE(excluded.last_date, service_intervals.last_date),
             manual_page=COALESCE(excluded.manual_page, service_intervals.manual_page),
             part_3d_id=COALESCE(excluded.part_3d_id, service_intervals.part_3d_id)""",
        (vehicle_id, task_name, interval_miles, interval_days, last_mileage, last_date,
         manual_page, part_3d_id, now()),
    )
    rows = _rows(
        "SELECT * FROM service_intervals WHERE vehicle_id = ? AND task_name = ?",
        (vehicle_id, task_name),
    )
    return rows[0]


def list_service_intervals(vehicle_id: int) -> list[dict]:
    return _rows(
        "SELECT * FROM service_intervals WHERE vehicle_id = ? ORDER BY task_name",
        (vehicle_id,),
    )


def get_service_interval(interval_id: int) -> dict | None:
    rows = _rows("SELECT * FROM service_intervals WHERE id = ?", (interval_id,))
    return rows[0] if rows else None


def update_service_interval(interval_id: int, fields: dict[str, Any]) -> dict | None:
    allowed = {
        "task_name", "interval_miles", "interval_days", "last_mileage",
        "last_date", "manual_page", "part_3d_id",
    }
    sets = []
    params: list[Any] = []
    for key, value in fields.items():
        if key in allowed:
            sets.append(f"{key} = ?")
            params.append(value)
    if sets:
        params.append(interval_id)
        _run(f"UPDATE service_intervals SET {', '.join(sets)} WHERE id = ?", tuple(params))
    return get_service_interval(interval_id)


def delete_service_interval(interval_id: int) -> None:
    _run("DELETE FROM service_intervals WHERE id = ?", (interval_id,))


# -------------------------------------------------------------- maintenance ----

def add_maintenance(device_id: int, note: str, mesh_name: str | None = None) -> dict:
    return add_maintenance_entry(
        device_id,
        {"note": note, "mesh_name": mesh_name, "work_performed": note},
    )


def add_maintenance_entry(device_id: int, fields: dict[str, Any]) -> dict:
    work = (fields.get("work_performed") or fields.get("note") or "").strip()
    note = (fields.get("note") or work).strip() or "(no description)"
    parts = fields.get("parts_json")
    if isinstance(parts, (list, tuple)):
        parts = json.dumps(list(parts))
    row_id = _run(
        """INSERT INTO maintenance_logs
           (device_id, mesh_name, note, service_date, mileage, category, work_performed,
            parts_json, cost, notes, photo_path, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            device_id,
            fields.get("mesh_name"),
            note,
            fields.get("service_date") or now()[:10],
            fields.get("mileage"),
            fields.get("category") or "",
            work,
            parts or "[]",
            fields.get("cost"),
            fields.get("notes") or "",
            fields.get("photo_path"),
            now(),
        ),
    )
    entry = get_maintenance_entry(row_id)
    return entry or {}


def get_maintenance_entry(entry_id: int) -> dict | None:
    rows = _rows("SELECT * FROM maintenance_logs WHERE id = ?", (entry_id,))
    if not rows:
        return None
    row = rows[0]
    row["parts"] = _json_field(row.pop("parts_json"), [])
    return row


def update_maintenance_entry(entry_id: int, fields: dict[str, Any]) -> dict | None:
    allowed = {
        "mesh_name", "note", "service_date", "mileage", "category",
        "work_performed", "parts_json", "cost", "notes", "photo_path",
    }
    sets = []
    params: list[Any] = []
    for key, value in fields.items():
        if key not in allowed:
            continue
        if key == "parts_json" and isinstance(value, (list, tuple)):
            value = json.dumps(list(value))
        sets.append(f"{key} = ?")
        params.append(value)
    if sets:
        params.append(entry_id)
        _run(f"UPDATE maintenance_logs SET {', '.join(sets)} WHERE id = ?", tuple(params))
    return get_maintenance_entry(entry_id)


def delete_maintenance_entry(entry_id: int) -> None:
    _run("DELETE FROM maintenance_logs WHERE id = ?", (entry_id,))


def list_maintenance(device_id: int, mesh_name: str | None = None) -> list[dict]:
    return list_maintenance_entries(device_id, mesh_name)


def list_maintenance_entries(device_id: int, mesh_name: str | None = None) -> list[dict]:
    if mesh_name:
        rows = _rows(
            "SELECT * FROM maintenance_logs WHERE device_id = ? AND mesh_name = ? ORDER BY id DESC",
            (device_id, mesh_name),
        )
    else:
        rows = _rows("SELECT * FROM maintenance_logs WHERE device_id = ? ORDER BY id DESC", (device_id,))
    for row in rows:
        row["parts"] = _json_field(row.pop("parts_json"), [])
    return rows


# ---------------------------------------------------------------- telemetry ----

def create_session(device_id: int, source_mode: str, summary: dict | None = None, notes: str = "") -> int:
    return _run(
        """INSERT INTO telemetry_sessions (device_id, started_at, source_mode, summary_json, notes)
           VALUES (?, ?, ?, ?, ?)""",
        (device_id, now(), source_mode, json.dumps(summary or {}), notes),
    )


def end_session(session_id: int, summary: dict) -> None:
    _run(
        "UPDATE telemetry_sessions SET ended_at = ?, summary_json = ? WHERE id = ?",
        (now(), json.dumps(summary), session_id),
    )


def delete_session(session_id: int) -> dict | None:
    """Remove one recording and its samples. Gaps elsewhere are untouched."""
    rows = _rows("SELECT * FROM telemetry_sessions WHERE id = ?", (session_id,))
    if not rows:
        return None
    row = rows[0]
    _run("DELETE FROM telemetry_samples WHERE session_id = ?", (session_id,))
    _run("DELETE FROM telemetry_sessions WHERE id = ?", (session_id,))
    return row


def set_session_notes(session_id: int, notes: str) -> None:
    _run("UPDATE telemetry_sessions SET notes = ? WHERE id = ?", (notes, session_id))


def get_session(session_id: int) -> dict | None:
    rows = _rows("SELECT * FROM telemetry_sessions WHERE id = ?", (session_id,))
    if not rows:
        return None
    row = rows[0]
    row["summary"] = _json_field(row.pop("summary_json"), {})
    return row


def list_sessions(device_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM telemetry_sessions WHERE device_id = ? ORDER BY id DESC", (device_id,))
    for row in rows:
        row["summary"] = _json_field(row.pop("summary_json"), {})
    return rows


def list_recordings(device_id: int) -> list[dict]:
    """Sessions that hold recorded samples, with their sample count and span."""
    rows = _rows(
        """SELECT telemetry_sessions.*,
                  COUNT(telemetry_samples.id) AS sample_count,
                  MIN(telemetry_samples.ts) AS first_ts,
                  MAX(telemetry_samples.ts) AS last_ts
           FROM telemetry_sessions
           LEFT JOIN telemetry_samples ON telemetry_samples.session_id = telemetry_sessions.id
           WHERE telemetry_sessions.device_id = ?
             AND telemetry_sessions.source_mode <> 'capture'
           GROUP BY telemetry_sessions.id
           HAVING sample_count > 0
           ORDER BY telemetry_sessions.id DESC""",
        (device_id,),
    )
    for row in rows:
        row["summary"] = _json_field(row.pop("summary_json"), {})
        if row.get("first_ts") is not None and row.get("last_ts") is not None:
            row["duration_s"] = round(float(row["last_ts"]) - float(row["first_ts"]), 2)
    return rows


def add_telemetry_samples(session_id: int, samples: list[tuple[float, str, float | None]]) -> int:
    """Batch-inserts ``(ts, pid, value)`` rows. The unit is derived from the PID."""
    if not samples:
        return 0
    rows = [
        (session_id, float(ts), pid, None if value is None else float(value), UNIT_BY_PID.get(pid, ""))
        for ts, pid, value in samples
    ]
    with _lock:
        conn = _connect()
        try:
            conn.executemany(
                "INSERT INTO telemetry_samples (session_id, ts, pid, value, unit) VALUES (?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()
            return len(rows)
        finally:
            conn.close()


def list_telemetry_samples(session_id: int) -> list[dict]:
    return _rows(
        "SELECT ts, pid, value, unit FROM telemetry_samples WHERE session_id = ? ORDER BY ts, id",
        (session_id,),
    )


def count_telemetry_samples(session_id: int) -> int:
    rows = _rows("SELECT COUNT(*) AS n FROM telemetry_samples WHERE session_id = ?", (session_id,))
    return int(rows[0]["n"]) if rows else 0


def add_dtc_event(
    session_id: int | None,
    vehicle_id: int,
    code: str,
    status: str = "active",
    freeze_frame: dict | None = None,
    ts: float | None = None,
) -> int:
    return _run(
        """INSERT INTO dtc_events (session_id, vehicle_id, code, status, freeze_frame_json, ts)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (session_id, vehicle_id, (code or "").upper(), status, json.dumps(freeze_frame or {}),
         float(ts if ts is not None else datetime.now(timezone.utc).timestamp())),
    )


def list_dtc_events(vehicle_id: int, limit: int = 100) -> list[dict]:
    rows = _rows(
        "SELECT * FROM dtc_events WHERE vehicle_id = ? ORDER BY ts DESC LIMIT ?",
        (vehicle_id, max(1, limit)),
    )
    for row in rows:
        row["freeze_frame"] = _json_field(row.pop("freeze_frame_json"), {})
    return rows


def dtc_events_for_session(session_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM dtc_events WHERE session_id = ? ORDER BY ts, id", (session_id,))
    for row in rows:
        row["freeze_frame"] = _json_field(row.pop("freeze_frame_json"), {})
    return rows


def latest_dtc_events(vehicle_id: int) -> list[dict]:
    """One row per code: the most recent event, so a re-set code replaces the old."""
    rows = _rows(
        """SELECT * FROM dtc_events WHERE id IN (
               SELECT MAX(id) FROM dtc_events WHERE vehicle_id = ? GROUP BY code
           ) ORDER BY ts DESC""",
        (vehicle_id,),
    )
    for row in rows:
        row["freeze_frame"] = _json_field(row.pop("freeze_frame_json"), {})
    return rows


def add_snapshot(
    device_id: int,
    session_id: int | None,
    trigger_reason: str,
    dtcs: list,
    ring: list,
    diagnosis_md: str,
) -> int:
    return _run(
        """INSERT INTO telemetry_snapshots
           (session_id, device_id, captured_at, trigger_reason, dtcs_json, pids_ring_json, ai_diagnosis_md)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (session_id, device_id, now(), trigger_reason, json.dumps(dtcs), json.dumps(ring), diagnosis_md),
    )


def list_snapshots(device_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM telemetry_snapshots WHERE device_id = ? ORDER BY id DESC", (device_id,))
    for row in rows:
        row["dtcs"] = _json_field(row["dtcs_json"], [])
        row["pids_ring"] = _json_field(row["pids_ring_json"], [])
    return rows


# ---------------------------------------------------------------- hotspots ----

def upsert_hotspot(device_id: int, model_id: str, mesh_name: str, fields: dict) -> dict:
    current = get_hotspot(device_id, model_id, mesh_name) or {}
    display = fields.get("display_name", current.get("display_name") or mesh_name.replace("_", " ").title())
    payload = (
        device_id,
        model_id,
        mesh_name,
        display,
        fields.get("subsystem", current.get("subsystem")),
        fields.get("spec_query", current.get("spec_query")),
        fields.get("manual_page", current.get("manual_page")),
        fields.get("part_number", current.get("part_number")),
        fields.get("service_interval", current.get("service_interval")),
        json.dumps(fields.get("dtc_codes", current.get("dtc_codes") or [])),
    )
    _run(
        """INSERT INTO part_hotspots
           (device_id, model_id, mesh_name, display_name, subsystem, spec_query, manual_page, part_number, service_interval, dtc_codes_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(device_id, model_id, mesh_name) DO UPDATE SET
             display_name=excluded.display_name,
             subsystem=excluded.subsystem,
             spec_query=excluded.spec_query,
             manual_page=excluded.manual_page,
             part_number=excluded.part_number,
             service_interval=excluded.service_interval,
             dtc_codes_json=excluded.dtc_codes_json""",
        payload,
    )
    return get_hotspot(device_id, model_id, mesh_name)


def list_hotspots(device_id: int, model_id: str | None = None) -> list[dict]:
    if model_id:
        rows = _rows(
            "SELECT * FROM part_hotspots WHERE device_id = ? AND model_id = ? ORDER BY mesh_name",
            (device_id, model_id),
        )
    else:
        rows = _rows("SELECT * FROM part_hotspots WHERE device_id = ? ORDER BY model_id, mesh_name", (device_id,))
    for row in rows:
        row["dtc_codes"] = _json_field(row.pop("dtc_codes_json"), [])
    return rows


def get_hotspot(device_id: int, model_id: str, mesh_name: str) -> dict | None:
    rows = _rows(
        "SELECT * FROM part_hotspots WHERE device_id = ? AND model_id = ? AND mesh_name = ?",
        (device_id, model_id, mesh_name),
    )
    if not rows:
        return None
    row = rows[0]
    row["dtc_codes"] = _json_field(row.pop("dtc_codes_json"), [])
    return row


def delete_hotspot(device_id: int, model_id: str, mesh_name: str) -> None:
    _run(
        "DELETE FROM part_hotspots WHERE device_id = ? AND model_id = ? AND mesh_name = ?",
        (device_id, model_id, mesh_name),
    )


# -------------------------------------------------------------------- voice ----

def add_voice_log(device_id: int | None, transcript: str, intent_type: str, action: dict, response_text: str) -> int:
    return _run(
        """INSERT INTO voice_audit_log (device_id, timestamp, transcript, intent_type, action_json, response_text)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (device_id, now(), transcript, intent_type, json.dumps(action), response_text),
    )


def list_voice_log(device_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM voice_audit_log WHERE device_id = ? ORDER BY id DESC LIMIT 50", (device_id,))
    for row in rows:
        row["action"] = _json_field(row.pop("action_json"), {})
    return rows


def get_voice_log(audit_id: int) -> dict | None:
    rows = _rows("SELECT * FROM voice_audit_log WHERE id = ?", (audit_id,))
    if not rows:
        return None
    row = rows[0]
    row["action"] = _json_field(row.pop("action_json"), {})
    return row


# ----------------------------------------------------------------- settings ----

def set_setting(key: str, value: str) -> None:
    _run(
        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_setting(key: str, default: str | None = None) -> str | None:
    rows = _rows("SELECT value FROM settings WHERE key = ?", (key,))
    return rows[0]["value"] if rows else default


def all_settings() -> dict[str, str]:
    rows = _rows("SELECT key, value FROM settings")
    return {row["key"]: row["value"] for row in rows}


# ------------------------------------------------------------- fuel maps ----
#
# A baseline map is written once. Revisions are separate rows and are the only
# thing an edit can touch, so the imported file always stays the reference.

def _tune_map_row(row: dict) -> dict:
    out = dict(row)
    for column in ("rpm_bins", "load_bins", "cells", "limits_json", "definition_json"):
        key = "limits" if column == "limits_json" else "definition" if column == "definition_json" else column
        out[key] = _json_field(out.pop(column, None), [] if key in {"rpm_bins", "load_bins", "cells"} else {})
    out["rows"] = len(out["cells"])
    out["cols"] = len(out["cells"][0]) if out["cells"] else 0
    return out


def add_tune_map(device_id: int, fields: dict) -> dict:
    map_id = _run(
        """INSERT INTO tune_maps
           (device_id, name, format, calibration_id, ecu, units, value_name,
            rpm_bins, load_bins, cells, limits_json, definition_json, sha256, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            device_id,
            fields["name"],
            fields["format"],
            fields["calibration_id"],
            fields.get("ecu") or "",
            fields["units"],
            fields.get("value_name") or "",
            json.dumps(fields["rpm_bins"]),
            json.dumps(fields["load_bins"]),
            json.dumps(fields["cells"]),
            json.dumps(fields.get("limits") or {}),
            json.dumps(fields.get("definition") or {}),
            fields["sha256"],
            now(),
        ),
    )
    return get_tune_map(map_id)


def list_tune_maps(device_id: int) -> list[dict]:
    return [_tune_map_row(row) for row in _rows("SELECT * FROM tune_maps WHERE device_id = ? ORDER BY id DESC", (device_id,))]


def get_tune_map(map_id: int) -> dict | None:
    rows = _rows("SELECT * FROM tune_maps WHERE id = ?", (map_id,))
    return _tune_map_row(rows[0]) if rows else None


def delete_tune_map(map_id: int) -> None:
    _run("DELETE FROM tune_maps WHERE id = ?", (map_id,))


def add_tune_log(map_id: int, device_id: int, filename: str, rows: int, samples: list) -> dict:
    log_id = _run(
        """INSERT INTO tune_logs (map_id, device_id, filename, rows, samples_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (map_id, device_id, filename, rows, json.dumps(samples), now()),
    )
    rows_out = _rows("SELECT * FROM tune_logs WHERE id = ?", (log_id,))
    return _tune_log_row(rows_out[0])


def _tune_log_row(row: dict) -> dict:
    out = dict(row)
    out["samples"] = _json_field(out.pop("samples_json", None), [])
    return out


def list_tune_logs(map_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM tune_logs WHERE map_id = ? ORDER BY id", (map_id,))
    out = []
    for row in rows:
        item = _tune_log_row(row)
        # The grid view needs the samples; the list view does not.
        item.pop("samples", None)
        out.append(item)
    return out


def tune_samples(map_id: int) -> list[dict]:
    samples: list[dict] = []
    for row in _rows("SELECT samples_json FROM tune_logs WHERE map_id = ? ORDER BY id", (map_id,)):
        samples.extend(_json_field(row["samples_json"], []))
    return samples


def _revision_row(row: dict) -> dict:
    out = dict(row)
    out["cells"] = _json_field(out.pop("cells", None), [])
    out["decisions"] = _json_field(out.pop("decisions_json", None), {})
    out["history"] = _json_field(out.pop("history_json", None), [])
    out["analysis"] = _json_field(out.pop("analysis_json", None), {})
    return out


def add_tune_revision(map_id: int, device_id: int, cells: list, decisions: dict, history: list,
                      analysis: dict, ai_note: str | None, label: str = "") -> dict:
    revision_id = _run(
        """INSERT INTO tune_revisions
           (map_id, device_id, label, state, cells, decisions_json, history_json,
            analysis_json, ai_note, created_at, updated_at)
           VALUES (?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?)""",
        (map_id, device_id, label, json.dumps(cells), json.dumps(decisions),
         json.dumps(history), json.dumps(analysis), ai_note, now(), now()),
    )
    return get_tune_revision(revision_id)


def get_tune_revision(revision_id: int) -> dict | None:
    rows = _rows("SELECT * FROM tune_revisions WHERE id = ?", (revision_id,))
    return _revision_row(rows[0]) if rows else None


def list_tune_revisions(map_id: int) -> list[dict]:
    rows = _rows(
        "SELECT id, map_id, device_id, label, state, analysis_json, ai_note, created_at, updated_at "
        "FROM tune_revisions WHERE map_id = ? ORDER BY id DESC",
        (map_id,),
    )
    out = []
    for row in rows:
        item = dict(row)
        item["analysis"] = _json_field(item.pop("analysis_json", None), {})
        out.append(item)
    return out


def update_tune_revision(revision_id: int, fields: dict) -> dict:
    allowed = {"label", "state", "cells", "decisions_json", "history_json", "analysis_json", "ai_note"}
    sets, params = [], []
    for key, value in fields.items():
        if key not in allowed:
            continue
        sets.append(f"{key} = ?")
        params.append(value)
    if sets:
        sets.append("updated_at = ?")
        params.append(now())
        params.append(revision_id)
        _run(f"UPDATE tune_revisions SET {', '.join(sets)} WHERE id = ?", tuple(params))
    return get_tune_revision(revision_id)


# ------------------------------------------------- module scans & captures ----

def add_module_scan(device_id: int, provider_id: str, payload: dict) -> dict:
    scan_id = _run(
        "INSERT INTO module_scans (device_id, provider_id, payload_json, created_at) VALUES (?, ?, ?, ?)",
        (device_id, provider_id, json.dumps(payload), now()),
    )
    rows = _rows("SELECT * FROM module_scans WHERE id = ?", (scan_id,))
    row = rows[0]
    return {"id": row["id"], "device_id": row["device_id"], "provider_id": row["provider_id"],
            "payload": json.loads(row["payload_json"]), "created_at": row["created_at"]}


def list_module_scans(device_id: int, limit: int = 20) -> list[dict]:
    rows = _rows(
        "SELECT * FROM module_scans WHERE device_id = ? ORDER BY id DESC LIMIT ?",
        (device_id, max(1, min(int(limit), 100))),
    )
    return [{"id": row["id"], "device_id": row["device_id"], "provider_id": row["provider_id"],
             "payload": json.loads(row["payload_json"]), "created_at": row["created_at"]} for row in rows]


def storage_report() -> dict:
    """How much room each vehicle's data takes, so the owner can prune it."""
    devices = _rows("SELECT id, name, nickname FROM devices ORDER BY COALESCE(nickname, name)")
    captures = {row["device_id"]: row for row in _rows(
        "SELECT device_id, COUNT(*) AS count, COALESCE(SUM(LENGTH(payload_json)), 0) AS bytes FROM captures GROUP BY device_id"
    )}
    sessions = {row["device_id"]: row for row in _rows(
        "SELECT device_id, COUNT(*) AS count FROM telemetry_sessions GROUP BY device_id"
    )}
    samples = {row["device_id"]: row for row in _rows(
        """SELECT telemetry_sessions.device_id AS device_id, COUNT(telemetry_samples.id) AS count
           FROM telemetry_samples JOIN telemetry_sessions ON telemetry_sessions.id = telemetry_samples.session_id
           GROUP BY telemetry_sessions.device_id"""
    )}
    rows = []
    for device in devices:
        capture = captures.get(device["id"], {})
        session = sessions.get(device["id"], {})
        sample = samples.get(device["id"], {})
        rows.append({
            "device_id": device["id"],
            "name": device["nickname"] or device["name"],
            "captures": int(capture.get("count") or 0),
            "capture_bytes": int(capture.get("bytes") or 0),
            "sessions": int(session.get("count") or 0),
            "samples": int(sample.get("count") or 0),
        })
    try:
        db_bytes = settings.db_path.stat().st_size
    except OSError:
        db_bytes = 0
    return {"db_bytes": db_bytes, "devices": rows}


def latest_module_scan(device_id: int) -> dict | None:
    rows = _rows("SELECT * FROM module_scans WHERE device_id = ? ORDER BY id DESC LIMIT 1", (device_id,))
    if not rows:
        return None
    row = rows[0]
    return {"id": row["id"], "device_id": row["device_id"], "provider_id": row["provider_id"],
            "payload": json.loads(row["payload_json"]), "created_at": row["created_at"]}


def add_capture(device_id: int, kind: str, filename: str, payload: dict, rows: int,
                source_sha: str = "", label: str = "", note: str = "") -> dict:
    capture_id = _run(
        """INSERT INTO captures (device_id, kind, filename, rows, payload_json, source_sha, label, note, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (device_id, kind, filename, rows, json.dumps(payload), source_sha, label, note, now()),
    )
    return get_capture(capture_id)


def _capture_row(row: dict) -> dict:
    return {**row, "payload": json.loads(row["payload_json"])}


def get_capture(capture_id: int) -> dict | None:
    rows = _rows("SELECT * FROM captures WHERE id = ?", (capture_id,))
    return _capture_row(rows[0]) if rows else None


def list_captures(device_id: int) -> list[dict]:
    return [_capture_row(row) for row in _rows(
        "SELECT * FROM captures WHERE device_id = ? ORDER BY id DESC", (device_id,)
    )]


def find_capture_by_sha(device_id: int, source_sha: str) -> dict | None:
    if not source_sha:
        return None
    rows = _rows(
        "SELECT * FROM captures WHERE device_id = ? AND source_sha = ? ORDER BY id LIMIT 1",
        (device_id, source_sha),
    )
    return _capture_row(rows[0]) if rows else None


def update_capture(capture_id: int, label: str | None = None, note: str | None = None) -> dict | None:
    row = get_capture(capture_id)
    if row is None:
        return None
    _run(
        "UPDATE captures SET label = ?, note = ? WHERE id = ?",
        (row["label"] if label is None else str(label)[:80].strip(),
         row["note"] if note is None else str(note)[:400].strip(),
         capture_id),
    )
    return get_capture(capture_id)


def delete_capture(capture_id: int) -> dict | None:
    """Remove one imported capture. The observed map reads this table, so its
    samples stop counting once the row is gone."""
    row = get_capture(capture_id)
    if row is None:
        return None
    _run("DELETE FROM captures WHERE id = ?", (capture_id,))
    return row


def device_sample_sessions(device_id: int) -> list[dict]:
    return _rows(
        "SELECT id, device_id, started_at, ended_at, source_mode FROM telemetry_sessions "
        "WHERE device_id = ? ORDER BY id", (device_id,)
    )


def session_samples(session_id: int) -> list[dict]:
    return _rows(
        "SELECT ts, pid, value, unit FROM telemetry_samples WHERE session_id = ? ORDER BY ts",
        (session_id,)
    )
