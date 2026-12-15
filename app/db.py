"""Telemetry and Interface Module (T.I.M.) — database entrypoint.

This module owns the SQLite connection helpers, the migration runner hook, and
the public data-access facade. The queries themselves live in
``app/repositories/`` and the schema changes live in ``app/migrations/``.
Every function that callers used before the split is still exported here with
the same name, parameters, and return shape.
"""

from __future__ import annotations

import shutil
import sqlite3

from app.config import settings
from app.migrations import run_migrations
from app.repositories.base import _connect, _lock, _rows, _run, now
from app.repositories.diagram_repo import (
    DEFAULT_CROP,
    _clean_crop,
    _clean_legend,
    _figure_row,
    add_figure,
    clamp_figures,
    delete_figure,
    get_figure,
    list_figures,
    update_figure,
)
from app.repositories.manual_repo import (
    add_manual,
    delete_manual,
    get_manual,
    get_page,
    list_manuals,
    replace_pages,
    set_manual_file,
    update_manual_pages,
)
from app.repositories.spec_repo import (
    add_maintenance,
    get_spec,
    list_maintenance,
    list_specs,
    upsert_spec,
    verify_spec,
)
from app.repositories.system_repo import (
    add_voice_log,
    all_settings,
    get_voice_log,
    list_voice_log,
    set_setting,
)
from app.repositories.telemetry_repo import (
    add_snapshot,
    create_session,
    end_session,
    list_chunks,
    list_sessions,
    list_snapshots,
    replace_chunks,
)
from app.repositories.vehicle_repo import (
    create_device,
    delete_device,
    get_device,
    get_vehicle,
    list_devices,
    update_device,
    upsert_vehicle,
)

__all__ = [
    "DEFAULT_CROP",
    "_clean_crop",
    "_clean_legend",
    "_connect",
    "_figure_row",
    "_lock",
    "_rows",
    "_run",
    "add_figure",
    "add_maintenance",
    "add_manual",
    "add_snapshot",
    "add_voice_log",
    "all_settings",
    "clamp_figures",
    "create_device",
    "create_session",
    "delete_device",
    "delete_figure",
    "delete_manual",
    "end_session",
    "get_device",
    "get_figure",
    "get_manual",
    "get_page",
    "get_spec",
    "get_vehicle",
    "get_voice_log",
    "init_db",
    "list_chunks",
    "list_devices",
    "list_figures",
    "list_maintenance",
    "list_manuals",
    "list_sessions",
    "list_snapshots",
    "list_specs",
    "list_voice_log",
    "now",
    "replace_chunks",
    "replace_pages",
    "reset_db",
    "set_manual_file",
    "set_setting",
    "update_device",
    "update_figure",
    "update_manual_pages",
    "upsert_spec",
    "upsert_vehicle",
    "verify_spec",
]


def init_db() -> None:
    """Create data folders, apply pending migrations, and add legacy columns."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    settings.model_dir.mkdir(parents=True, exist_ok=True)
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = _connect()
        try:
            run_migrations(conn)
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
