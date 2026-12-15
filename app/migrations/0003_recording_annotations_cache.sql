-- Tables added by telemetry recording, diagram pins, and the ELM327 protocol cache.
-- The services also create these tables on demand, so this migration just
-- records them for fresh databases and keeps the version history complete.

CREATE TABLE IF NOT EXISTS telemetry_recordings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    session_id INTEGER,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    source_mode TEXT,
    label TEXT NOT NULL DEFAULT '',
    sample_count INTEGER NOT NULL DEFAULT 0,
    duration_s REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS telemetry_recording_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recording_id INTEGER NOT NULL REFERENCES telemetry_recordings(id) ON DELETE CASCADE,
    t REAL NOT NULL,
    pids_json TEXT NOT NULL,
    dtcs_json TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_recording_samples_recording_t
    ON telemetry_recording_samples (recording_id, t);

CREATE TABLE IF NOT EXISTS figure_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    figure_id INTEGER NOT NULL REFERENCES figures(id) ON DELETE CASCADE,
    page_index INTEGER NOT NULL,
    x REAL NOT NULL,
    y REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'note',
    text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS elm_protocol_cache (
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    adapter_key TEXT NOT NULL,
    protocol TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (device_id, adapter_key)
);
