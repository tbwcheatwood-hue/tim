"""Backup and restore for the local T.I.M. data folder.

A backup is one zip with a consistent copy of the SQLite database plus every
file in the data folder (manuals, sounds, generated seed files). Figures,
specs, legend links, and snapshots live in the database, so they travel too.
The desktop cache, the window profile, and the log stay out of the zip.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from app import version
from app.config import settings

DB_NAME = "tim.db"
MANIFEST_NAME = "tim-backup.json"
BACKUP_FORMAT = "tim-backup"
BACKUP_FORMAT_VERSION = 1

# Rebuilt on demand or machine-specific: never copied into a backup or restored from one.
PROTECTED_TOP_LEVEL = {"desktop-cache", "desktop-profile", "tim.log", "desktop.json", ".copied-from-checkout"}
SKIP_DIR_NAMES = {"__pycache__"}
REQUIRED_TABLES = {"devices", "manuals", "specs", "telemetry_snapshots"}
COUNT_TABLES = {
    "devices": "devices",
    "manuals": "manuals",
    "figures": "figures",
    "specs": "specs",
    "snapshots": "telemetry_snapshots",
}
EMPTY_COUNTS = {key: 0 for key in COUNT_TABLES}

# A restore unpacks the zip into the data folder. Refuse files larger than this.
MAX_UNCOMPRESSED_BYTES = 8 * 1024 * 1024 * 1024
MAX_ENTRIES = 20000


def backup_filename() -> str:
    return f"T.I.M.-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"


def _counts(conn: sqlite3.Connection) -> dict:
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    counts = {}
    for key, table in COUNT_TABLES.items():
        if table in tables:
            counts[key] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        else:
            counts[key] = 0
    return counts


def data_counts() -> dict:
    """Row counts for the live data folder. Used by the Settings page and restore result."""
    if not settings.db_path.is_file():
        return dict(EMPTY_COUNTS)
    conn = sqlite3.connect(settings.db_path)
    try:
        return _counts(conn)
    except sqlite3.Error:
        return dict(EMPTY_COUNTS)
    finally:
        conn.close()


def _skip_top_level(name: str) -> bool:
    if name in PROTECTED_TOP_LEVEL or name == MANIFEST_NAME:
        return True
    # The live database and its write-ahead files are replaced by one snapshot.
    return name == DB_NAME or name.startswith(f"{DB_NAME}-")


def _compression(name: str) -> int:
    if Path(name).suffix.lower() in {".json", ".txt", ".md", ".csv", ".log"}:
        return zipfile.ZIP_DEFLATED
    return zipfile.ZIP_STORED


def create_backup(target: Path) -> dict:
    """Write one zip with a consistent database copy and the rest of the data folder."""
    data_dir = settings.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    counts = dict(EMPTY_COUNTS)
    with tempfile.TemporaryDirectory(prefix="tim-backup-") as tmp:
        snapshot = Path(tmp) / DB_NAME
        if settings.db_path.is_file():
            source = sqlite3.connect(settings.db_path)
            try:
                copy = sqlite3.connect(snapshot)
                try:
                    # The SQLite backup API reads a clean copy, including rows still in the WAL.
                    source.backup(copy)
                    counts = _counts(copy)
                finally:
                    copy.close()
            finally:
                source.close()
        with zipfile.ZipFile(target, "w", allowZip64=True) as archive:
            if snapshot.is_file():
                archive.write(snapshot, DB_NAME, compress_type=zipfile.ZIP_DEFLATED)
            for root, dirs, files in os.walk(data_dir):
                root_path = Path(root)
                rel_root = root_path.relative_to(data_dir)
                top = rel_root == Path(".")
                if top:
                    dirs[:] = [name for name in dirs if name not in PROTECTED_TOP_LEVEL]
                dirs[:] = sorted(name for name in dirs if name not in SKIP_DIR_NAMES)
                for name in sorted(files):
                    if top and _skip_top_level(name):
                        continue
                    path = root_path / name
                    if path.is_symlink() or not path.is_file():
                        continue
                    archive.write(path, (rel_root / name).as_posix(), compress_type=_compression(name))
            manifest = {
                "format": BACKUP_FORMAT,
                "format_version": BACKUP_FORMAT_VERSION,
                "app_version": version.version_string(),
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "counts": counts,
            }
            archive.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2))
    return manifest


def write_backup_file(directory: Path | None = None) -> tuple[Path, dict]:
    """Build a backup in a temporary file that the caller sends, then deletes."""
    folder = directory or Path(tempfile.gettempdir())
    folder.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix="tim-backup-", suffix=".zip", dir=str(folder))
    os.close(handle)
    target = Path(name)
    try:
        manifest = create_backup(target)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target, manifest


def inspect_backup(zip_path: Path) -> dict:
    """Check the zip structure and manifest without touching live data."""
    try:
        with zipfile.ZipFile(zip_path) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ENTRIES:
                raise ValueError("The backup file has too many files to restore.")
            seen: set[str] = set()
            total = 0
            for info in infos:
                name = info.filename
                if (
                    not name
                    or name.startswith("/")
                    or "\\" in name
                    or ".." in name.split("/")
                    or ":" in name
                ):
                    raise ValueError("The backup file has an unsafe path. Nothing was changed.")
                folded = name.lower()
                if folded in seen:
                    raise ValueError("The backup file has duplicate entries. Nothing was changed.")
                seen.add(folded)
                total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise ValueError("The backup file is too large to restore. Nothing was changed.")
            names = {info.filename for info in infos}
            if MANIFEST_NAME not in names or DB_NAME not in names:
                raise ValueError("This file is not a T.I.M. backup. It needs the backup manifest and database.")
            raw = archive.read(MANIFEST_NAME).decode("utf-8", errors="replace")
    except zipfile.BadZipFile as exc:
        raise ValueError("This file is not a zip backup. Nothing was changed.") from exc
    try:
        manifest = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("The backup manifest is damaged. Nothing was changed.") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != BACKUP_FORMAT:
        raise ValueError("This file is not a T.I.M. backup. Nothing was changed.")
    try:
        format_version = int(manifest.get("format_version", 0))
    except (TypeError, ValueError):
        format_version = -1
    if format_version > BACKUP_FORMAT_VERSION:
        raise ValueError("This backup was made by a newer T.I.M. Update T.I.M., then restore it again.")
    return manifest


def _extract(zip_path: Path, staging: Path) -> None:
    staging.mkdir(parents=True, exist_ok=False)
    root = staging.resolve()
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            if info.is_dir() or info.filename == MANIFEST_NAME:
                continue
            target = staging / info.filename
            try:
                target.resolve().relative_to(root)
            except (ValueError, OSError) as exc:
                raise ValueError("The backup file has an unsafe path. Nothing was changed.") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)


def _validate_db(path: Path) -> dict:
    try:
        conn = sqlite3.connect(path)
        try:
            result = conn.execute("PRAGMA integrity_check").fetchone()
            if not result or result[0] != "ok":
                raise ValueError("The database in the backup is damaged. Nothing was changed.")
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            missing = REQUIRED_TABLES - tables
            if missing:
                raise ValueError(
                    "The database in the backup is not a T.I.M. database (missing "
                    + ", ".join(sorted(missing))
                    + "). Nothing was changed."
                )
            return _counts(conn)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise ValueError("The database in the backup cannot be read. Nothing was changed.") from exc


def restore_backup(zip_path: Path) -> dict:
    """Replace all local data with the backup. Current data is kept until the new data checks out."""
    manifest = inspect_backup(zip_path)
    data_dir = settings.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    staging = data_dir.parent / f".tim-restore-{stamp}"
    old = data_dir.parent / f".tim-before-restore-{stamp}"
    moved_old: list[str] = []
    moved_new: list[str] = []
    try:
        _extract(zip_path, staging)
        _validate_db(staging / DB_NAME)
        for folder in ("uploads", "models3d", "audio"):
            (staging / folder).mkdir(parents=True, exist_ok=True)
        # Swap contents in place so the open desktop cache, profile, and log stay untouched.
        with _swap_lock():
            old.mkdir(parents=True, exist_ok=True)
            try:
                for item in sorted(data_dir.iterdir(), key=lambda path: path.name):
                    if item.name in PROTECTED_TOP_LEVEL:
                        continue
                    shutil.move(str(item), str(old / item.name))
                    moved_old.append(item.name)
                for item in sorted(staging.iterdir(), key=lambda path: path.name):
                    shutil.move(str(item), str(data_dir / item.name))
                    moved_new.append(item.name)
            except Exception:
                for name in reversed(moved_new):
                    target = data_dir / name
                    if target.is_dir():
                        shutil.rmtree(target, ignore_errors=True)
                    else:
                        target.unlink(missing_ok=True)
                for name in reversed(moved_old):
                    source = old / name
                    if source.exists():
                        shutil.move(str(source), str(data_dir / name))
                raise
        from app import db

        db.init_db()
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(old, ignore_errors=True)
    return {"ok": True, "counts": data_counts(), "manifest": manifest, "data_dir": str(data_dir)}


def _swap_lock():
    from app import db

    return db._lock
