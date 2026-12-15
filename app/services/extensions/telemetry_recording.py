"""Telemetry session recording storage for T.I.M.

Live OBD sessions can record their timestamped PID stream into SQLite. The
recorded samples drive playback at 0.5x, 1x, or 2x speed and scrubbing to a
chosen timestamp. Tables are created lazily so old databases upgrade in place.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Any

from app import db

_lock = threading.RLock()
_active: dict[int, "ActiveRecording"] = {}

FLUSH_EVERY = 50
VALID_SPEEDS = (0.5, 1.0, 2.0)
MAX_SAMPLE_PAYLOAD = 5000

SCHEMA = """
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
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _ensure_schema() -> None:
    with db._lock:
        conn = db._connect()
        try:
            conn.executescript(SCHEMA)
            conn.commit()
        finally:
            conn.close()


class ActiveRecording:
    """In-memory buffer for the recording that is currently running."""

    def __init__(
        self,
        recording_id: int,
        device_id: int,
        session_id: int | None,
        source_mode: str | None,
        started_at: str,
    ) -> None:
        self.recording_id = int(recording_id)
        self.device_id = int(device_id)
        self.session_id = session_id
        self.source_mode = source_mode
        self.started_at = started_at
        self._started_mono = time.monotonic()
        self._buffer: list[tuple[float, str, str]] = []
        self.sample_count = 0
        self.last_t = 0.0

    def add(self, pids: dict, dtcs: list[str], elapsed: float | None = None) -> None:
        if elapsed is None:
            elapsed = max(0.0, time.monotonic() - self._started_mono)
        t = round(max(float(elapsed), self.last_t), 3)
        self.last_t = t
        self._buffer.append((t, json.dumps(pids or {}), json.dumps(list(dtcs or []))))
        self.sample_count += 1
        if len(self._buffer) >= FLUSH_EVERY:
            self.flush()

    def flush(self) -> None:
        if not self._buffer:
            return
        rows = self._buffer
        self._buffer = []
        with db._lock:
            conn = db._connect()
            try:
                conn.executemany(
                    "INSERT INTO telemetry_recording_samples (recording_id, t, pids_json, dtcs_json) VALUES (?, ?, ?, ?)",
                    [(self.recording_id, t, pids, dtcs) for t, pids, dtcs in rows],
                )
                conn.commit()
            finally:
                conn.close()


def start_recording(
    device_id: int,
    session_id: int | None = None,
    source_mode: str | None = None,
    label: str = "",
) -> dict:
    """Begin recording the samples of a live session."""
    _ensure_schema()
    key = int(device_id)
    with _lock:
        if key in _active:
            raise RuntimeError("A recording is already running for this device")
        started_at = _now()
        with db._lock:
            conn = db._connect()
            try:
                cursor = conn.execute(
                    "INSERT INTO telemetry_recordings (device_id, session_id, started_at, source_mode, label) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (key, session_id, started_at, source_mode, label or ""),
                )
                conn.commit()
                recording_id = int(cursor.lastrowid)
            finally:
                conn.close()
        _active[key] = ActiveRecording(recording_id, key, session_id, source_mode, started_at)
    return {"ok": True, "recording_id": recording_id, "started_at": started_at, "device_id": key}


def record_sample(device_id: int, pids: dict, dtcs: list[str]) -> None:
    """Append one tick to the active recording. Cheap no-op when not recording."""
    key = int(device_id)
    if key not in _active:
        return
    with _lock:
        active = _active.get(key)
        if active is not None:
            active.add(pids, dtcs)


def is_recording(device_id: int) -> bool:
    return int(device_id) in _active


def active_recording(device_id: int) -> dict | None:
    active = _active.get(int(device_id))
    if active is None:
        return None
    return {
        "recording_id": active.recording_id,
        "device_id": active.device_id,
        "session_id": active.session_id,
        "source_mode": active.source_mode,
        "started_at": active.started_at,
        "sample_count": active.sample_count,
        "elapsed_s": round(active.last_t, 3),
    }


def stop_recording(device_id: int) -> dict | None:
    """Finish the active recording for a device and flush its samples. None when not recording."""
    key = int(device_id)
    with _lock:
        active = _active.pop(key, None)
    if active is None:
        return None
    active.flush()
    ended_at = _now()
    duration = round(active.last_t, 3)
    with db._lock:
        conn = db._connect()
        try:
            conn.execute(
                "UPDATE telemetry_recordings SET ended_at = ?, sample_count = ?, duration_s = ? WHERE id = ?",
                (ended_at, active.sample_count, duration, active.recording_id),
            )
            conn.commit()
        finally:
            conn.close()
    return {
        "ok": True,
        "recording_id": active.recording_id,
        "sample_count": active.sample_count,
        "duration_s": duration,
    }


def stop_all_recordings() -> list[dict]:
    results = []
    for device_id in list(_active):
        result = stop_recording(device_id)
        if result:
            results.append(result)
    return results


def _recording_payload(row: dict) -> dict:
    return {
        "id": row["id"],
        "device_id": row["device_id"],
        "session_id": row.get("session_id"),
        "started_at": row["started_at"],
        "ended_at": row.get("ended_at"),
        "source_mode": row.get("source_mode"),
        "label": row.get("label") or "",
        "sample_count": int(row.get("sample_count") or 0),
        "duration_s": round(float(row.get("duration_s") or 0.0), 3),
    }


def list_recordings(device_id: int) -> list[dict]:
    _ensure_schema()
    rows = db._rows(
        "SELECT * FROM telemetry_recordings WHERE device_id = ? ORDER BY id DESC",
        (int(device_id),),
    )
    return [_recording_payload(row) for row in rows]


def get_recording(recording_id: int) -> dict | None:
    _ensure_schema()
    rows = db._rows("SELECT * FROM telemetry_recordings WHERE id = ?", (int(recording_id),))
    return _recording_payload(rows[0]) if rows else None


def delete_recording(recording_id: int) -> bool:
    _ensure_schema()
    rows = db._rows("SELECT id, device_id FROM telemetry_recordings WHERE id = ?", (int(recording_id),))
    if not rows:
        return False
    if is_recording(rows[0]["device_id"]) and _active.get(rows[0]["device_id"]).recording_id == int(recording_id):
        stop_recording(rows[0]["device_id"])
    db._run("DELETE FROM telemetry_recordings WHERE id = ?", (int(recording_id),))
    return True


def _decode_samples(rows: list[dict]) -> list[dict]:
    return [
        {
            "t": round(float(row["t"]), 3),
            "pids": json.loads(row["pids_json"] or "{}"),
            "dtcs": json.loads(row["dtcs_json"] or "[]"),
        }
        for row in rows
    ]


def load_samples(recording_id: int) -> list[dict]:
    """Every recorded sample in time order. Used by the replay source."""
    _ensure_schema()
    rows = db._rows(
        "SELECT t, pids_json, dtcs_json FROM telemetry_recording_samples WHERE recording_id = ? ORDER BY t, id",
        (int(recording_id),),
    )
    return _decode_samples(rows)


def get_samples(
    recording_id: int,
    start_s: float | None = None,
    end_s: float | None = None,
    limit: int = MAX_SAMPLE_PAYLOAD,
) -> list[dict]:
    """Recorded samples in a time window, evenly thinned when the count passes ``limit``."""
    _ensure_schema()
    clauses = ["recording_id = ?"]
    params: list[Any] = [int(recording_id)]
    if start_s is not None:
        clauses.append("t >= ?")
        params.append(float(start_s))
    if end_s is not None:
        clauses.append("t <= ?")
        params.append(float(end_s))
    where = " AND ".join(clauses)
    limit = max(1, int(limit))
    total = int(db._rows(f"SELECT COUNT(*) AS n FROM telemetry_recording_samples WHERE {where}", tuple(params))[0]["n"])
    if total <= limit:
        rows = db._rows(
            f"SELECT t, pids_json, dtcs_json FROM telemetry_recording_samples WHERE {where} ORDER BY t, id",
            tuple(params),
        )
    else:
        step = -(-total // limit)
        rows = db._rows(
            "SELECT t, pids_json, dtcs_json FROM ("
            "SELECT t, pids_json, dtcs_json, (ROW_NUMBER() OVER (ORDER BY t, id) - 1) AS rn "
            f"FROM telemetry_recording_samples WHERE {where}"
            ") WHERE rn % ? = 0 ORDER BY t LIMIT ?",
            tuple(params) + (step, limit),
        )
    return _decode_samples(rows)
