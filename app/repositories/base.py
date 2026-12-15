"""Shared SQLite connection, lock, and query helpers for repositories."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone

from app.config import settings

_lock = threading.Lock()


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
