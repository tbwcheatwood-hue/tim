-- Base schema for Telemetry and Interface Module (T.I.M.).
-- Idempotent: older databases created before the migration runner keep their
-- existing tables and rows, and any missing table (for example figures) is made.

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
