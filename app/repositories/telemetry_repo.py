"""Telemetry sessions, snapshots, and search chunks."""

from __future__ import annotations

import json

from app.repositories.base import _connect, _lock, _rows, _run, now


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
        row["dtcs"] = json.loads(row.pop("dtcs_json"))
        row["pids_ring"] = json.loads(row.pop("pids_ring_json"))
    return rows
