"""Versioned migrations upgrade old databases without losing rows."""

from __future__ import annotations

import sqlite3

from app import db
from app.config import settings
from app.migrations import discover_migrations, run_migrations
from app.repositories import diagram_repo, manual_repo, spec_repo, telemetry_repo, vehicle_repo

OLD_SCHEMA = """
CREATE TABLE devices (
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
    created_at TEXT NOT NULL
);
CREATE TABLE manuals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE manual_pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    manual_id INTEGER NOT NULL REFERENCES manuals(id) ON DELETE CASCADE,
    page_num INTEGER NOT NULL,
    text TEXT NOT NULL,
    UNIQUE(manual_id, page_num)
);
CREATE TABLE chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    manual_id INTEGER,
    page_num INTEGER,
    text TEXT NOT NULL,
    embedding BLOB
);
CREATE TABLE specs (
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
CREATE TABLE vehicles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL UNIQUE REFERENCES devices(id) ON DELETE CASCADE,
    year INTEGER,
    make TEXT,
    model TEXT,
    engine_code TEXT,
    vin TEXT,
    profile_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE maintenance_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    mesh_name TEXT,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE telemetry_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    source_mode TEXT NOT NULL,
    summary_json TEXT DEFAULT '{}'
);
CREATE TABLE telemetry_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER,
    device_id INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    captured_at TEXT NOT NULL,
    trigger_reason TEXT NOT NULL,
    dtcs_json TEXT NOT NULL,
    pids_ring_json TEXT NOT NULL,
    ai_diagnosis_md TEXT
);
CREATE TABLE voice_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER,
    timestamp TEXT NOT NULL,
    transcript TEXT NOT NULL,
    intent_type TEXT,
    action_json TEXT,
    response_text TEXT
);
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

OLD_ROWS = """
INSERT INTO devices (id, name, kind, year, make, model, engine_code, notes, model3d_id, custom_model, created_at)
VALUES (1, 'Old CR-V', 'vehicle', 1998, 'Honda', 'CR-V', 'B20B', 'My notes', 'inline4_engine', NULL, '2026-01-01T00:00:00+00:00');
INSERT INTO vehicles (device_id, year, make, model, engine_code, vin, profile_json)
VALUES (1, 1998, 'Honda', 'CR-V', 'B20B', NULL, '{"fuel": "gasoline"}');
INSERT INTO manuals (id, device_id, filename, stored_name, page_count, created_at)
VALUES (1, 1, 'old.pdf', '1-1.pdf', 2, '2026-01-01T00:00:00+00:00');
INSERT INTO manual_pages (manual_id, page_num, text) VALUES (1, 1, 'Cylinder head bolt torque: 63 Nm.');
INSERT INTO chunks (device_id, manual_id, page_num, text, embedding) VALUES (1, 1, 1, 'Cylinder head bolt torque: 63 Nm.', X'00');
INSERT INTO specs (device_id, name, value, unit, source_page, manual_id, part_number, verified, mesh_name)
VALUES (1, 'Cylinder head bolt torque', '63', 'Nm', 1, 1, NULL, 1, 'cylinder_head');
INSERT INTO telemetry_snapshots (id, session_id, device_id, captured_at, trigger_reason, dtcs_json, pids_ring_json, ai_diagnosis_md)
VALUES (1, NULL, 1, '2026-01-01T00:00:00+00:00', 'manual', '["P0171"]', '[]', '# Old diagnosis');
INSERT INTO voice_audit_log (device_id, timestamp, transcript, intent_type, action_json, response_text)
VALUES (1, '2026-01-01T00:00:00+00:00', 'pull codes', 'diagnostic', '{}', 'No codes.');
INSERT INTO settings (key, value) VALUES ('whisper_model', 'base.en');
"""


def _table_names() -> set[str]:
    return {row["name"] for row in db._rows("SELECT name FROM sqlite_master WHERE type='table'")}


def test_fresh_database_records_every_migration(client):
    versions = [version for version, _name, _path in discover_migrations()]
    assert versions and versions == sorted(versions)
    assert len(versions) == len(set(versions))
    rows = db._rows("SELECT version, name, applied_at FROM schema_migrations ORDER BY version")
    assert [row["version"] for row in rows] == versions
    assert all(row["applied_at"] for row in rows)
    assert {"devices", "manuals", "manual_pages", "chunks", "specs", "vehicles", "maintenance_logs", "telemetry_sessions", "telemetry_snapshots", "figures", "voice_audit_log", "settings", "schema_migrations"} <= _table_names()
    indexes = {row["name"] for row in db._rows("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"idx_specs_device", "idx_manuals_device", "idx_figures_device"} <= indexes

    before = len(rows)
    db.init_db()
    db.init_db()
    after = db._rows("SELECT version FROM schema_migrations")
    assert len(after) == before


def test_migration_runner_is_idempotent(tmp_path):
    conn = sqlite3.connect(tmp_path / "m.db")
    try:
        assert run_migrations(conn) == [version for version, _name, _path in discover_migrations()]
        assert run_migrations(conn) == []
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"devices", "figures", "schema_migrations"} <= tables
    finally:
        conn.close()


def test_old_database_upgrades_without_losing_rows(client):
    settings.db_path.unlink(missing_ok=True)
    for suffix in ("-wal", "-shm"):
        settings.db_path.with_name(settings.db_path.name + suffix).unlink(missing_ok=True)
    conn = sqlite3.connect(settings.db_path)
    try:
        conn.executescript(OLD_SCHEMA)
        conn.executescript(OLD_ROWS)
        conn.commit()
        old_tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "figures" not in old_tables
        assert "schema_migrations" not in old_tables
    finally:
        conn.close()

    db.init_db()

    device = db.get_device(1)
    assert device["name"] == "Old CR-V"
    assert device["notes"] == "My notes"
    assert "seed_tag" in device and device["seed_tag"] is None
    assert db.get_vehicle(1)["profile"] == {"fuel": "gasoline"}

    manual = db.get_manual(1)
    assert manual["filename"] == "old.pdf"
    assert manual["page_count"] == 2
    assert "sha256" in manual and manual["sha256"] is None
    assert db.get_page(1, 1)["text"].startswith("Cylinder head bolt")

    specs = db.list_specs(1)
    assert len(specs) == 1
    assert specs[0]["name"] == "Cylinder head bolt torque"
    assert specs[0]["verified"] is True

    snapshots = db.list_snapshots(1)
    assert len(snapshots) == 1
    assert snapshots[0]["dtcs"] == ["P0171"]
    assert snapshots[0]["ai_diagnosis_md"] == "# Old diagnosis"
    assert "source_mode" in snapshots[0] and snapshots[0]["source_mode"] is None

    assert len(db.list_voice_log(1)) == 1
    assert db.all_settings()["whisper_model"] == "base.en"
    assert "figures" in _table_names()
    assert db.list_figures(1) == []

    versions = [row["version"] for row in db._rows("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [version for version, _name, _path in discover_migrations()]

    # New columns work after the upgrade.
    new_snapshot = db.add_snapshot(1, None, "manual", [], [], "new", "simulator")
    assert new_snapshot
    assert db.list_snapshots(1)[0]["source_mode"] == "simulator"

    # A second start changes nothing.
    db.init_db()
    assert db.get_device(1)["name"] == "Old CR-V"
    assert len(db._rows("SELECT version FROM schema_migrations")) == len(versions)


def test_dropped_legacy_column_comes_back_on_start(client):
    db._run("ALTER TABLE devices DROP COLUMN seed_tag")
    before = {row["name"] for row in db._rows("PRAGMA table_info(devices)")}
    assert "seed_tag" not in before
    db.init_db()
    after = {row["name"] for row in db._rows("PRAGMA table_info(devices)")}
    assert "seed_tag" in after


def test_repositories_share_the_db_facade_behavior(client):
    device = vehicle_repo.create_device("Repo car", kind="vehicle", year=2000, make="Honda", model="CR-V")
    assert db.get_device(device["id"])["name"] == "Repo car"
    vehicle_repo.update_device(device["id"], {"notes": "via repo"})
    assert db.get_device(device["id"])["notes"] == "via repo"
    assert vehicle_repo.get_vehicle(device["id"])["year"] == 2000

    manual_id = manual_repo.add_manual(device["id"], "repo.pdf", "1-repo.pdf", 1)
    manual_repo.replace_pages(manual_id, [(1, "Intake manifold torque: 22 Nm.")])
    assert db.get_page(manual_id, 1)["text"].startswith("Intake manifold")
    manual_repo.update_manual_pages(manual_id, 1)
    assert db.get_manual(manual_id)["page_count"] == 1

    spec_repo.upsert_spec(device["id"], "Intake manifold torque", "22", "Nm", 1, manual_id, None, 0, "intake_manifold")
    assert db.list_specs(device["id"])[0]["value"] == "22"
    spec = db.list_specs(device["id"])[0]
    assert spec_repo.verify_spec(spec["id"])["verified"] is True

    telemetry_repo.replace_chunks(device["id"], manual_id, [(1, "Intake manifold torque: 22 Nm.", b"v")])
    assert len(db.list_chunks(device["id"])) == 1
    telemetry_repo.create_session(device["id"], "simulator")
    assert len(db.list_sessions(device["id"])) == 1

    figure = diagram_repo.add_figure(device["id"], manual_id, "Intake", 0)
    assert db.get_figure(figure["id"])["title"] == "Intake"
    assert diagram_repo.update_figure(figure["id"], {"notes": "check bolts"})["notes"] == "check bolts"
    diagram_repo.delete_figure(figure["id"])
    assert db.get_figure(figure["id"]) is None
