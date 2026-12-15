"""Apply numbered SQL migrations once and record them in schema_migrations.

Each file in this folder is named ``NNNN_name.sql``. A migration runs inside
its own script, then its version is recorded. Existing databases made before
the runner existed have all or most tables already; the initial migration uses
``CREATE TABLE IF NOT EXISTS`` so it is safe to apply to them without data loss.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parent
MIGRATION_PATTERN = re.compile(r"^(\d+)_.+\.sql$")

SCHEMA_MIGRATIONS_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
)
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def discover_migrations(directory: Path | None = None) -> list[tuple[int, str, Path]]:
    """Return (version, name, path) for every migration file, ordered by version."""
    folder = directory or MIGRATIONS_DIR
    found: list[tuple[int, str, Path]] = []
    for path in sorted(folder.glob("*.sql")):
        match = MIGRATION_PATTERN.match(path.name)
        if not match:
            continue
        found.append((int(match.group(1)), path.name, path))
    versions = [version for version, _name, _path in found]
    if len(versions) != len(set(versions)):
        raise RuntimeError("Duplicate migration version numbers found")
    return sorted(found, key=lambda item: item[0])


def applied_versions(conn: sqlite3.Connection) -> list[int]:
    return [int(row[0]) for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]


def run_migrations(conn: sqlite3.Connection, directory: Path | None = None) -> list[int]:
    """Apply pending migrations on this connection. Returns the versions applied now."""
    conn.execute(SCHEMA_MIGRATIONS_SQL)
    conn.commit()
    done = set(applied_versions(conn))
    newly: list[int] = []
    for version, name, path in discover_migrations(directory):
        if version in done:
            continue
        sql = path.read_text(encoding="utf-8")
        conn.executescript(sql)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (version, name, _now()),
        )
        conn.commit()
        newly.append(version)
    return newly
