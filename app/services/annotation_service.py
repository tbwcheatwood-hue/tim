"""Pinned diagram annotations (torque specs, part numbers, notes).

A pin lives at a normalized page coordinate (x, y in 0..1) on one PDF page.
Pins belong to a saved figure and go away with it (ON DELETE CASCADE).
"""

from __future__ import annotations

import sqlite3

from app import db

KINDS = ("torque", "part", "note")
MAX_TEXT = 400

SCHEMA = """
CREATE TABLE IF NOT EXISTS figure_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    figure_id INTEGER NOT NULL REFERENCES figures(id) ON DELETE CASCADE,
    page_index INTEGER NOT NULL,
    x REAL NOT NULL,
    y REAL NOT NULL,
    kind TEXT NOT NULL DEFAULT 'note',
    text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
)
"""


def _ensure(conn: sqlite3.Connection) -> None:
    conn.execute(SCHEMA)


def _payload(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "figure_id": row["figure_id"],
        "page_index": row["page_index"],
        "x": row["x"],
        "y": row["y"],
        "kind": row["kind"],
        "text": row["text"],
        "created_at": row["created_at"],
    }


def list_annotations(figure_id: int) -> list[dict]:
    with db._lock:
        conn = db._connect()
        try:
            _ensure(conn)
            rows = conn.execute(
                "SELECT * FROM figure_annotations WHERE figure_id = ? ORDER BY id",
                (figure_id,),
            ).fetchall()
            return [_payload(row) for row in rows]
        finally:
            conn.close()


def add_annotation(figure_id: int, page_index: int, x: float, y: float, kind: str, text: str) -> dict:
    with db._lock:
        conn = db._connect()
        try:
            _ensure(conn)
            cursor = conn.execute(
                "INSERT INTO figure_annotations (figure_id, page_index, x, y, kind, text, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (figure_id, page_index, float(x), float(y), kind, text, db.now()),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM figure_annotations WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            return _payload(row)
        finally:
            conn.close()


def delete_annotation(annotation_id: int) -> bool:
    with db._lock:
        conn = db._connect()
        try:
            _ensure(conn)
            cursor = conn.execute("DELETE FROM figure_annotations WHERE id = ?", (annotation_id,))
            conn.commit()
            return cursor.rowcount > 0
        finally:
            conn.close()
