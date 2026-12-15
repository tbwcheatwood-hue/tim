"""Voice history and application settings."""

from __future__ import annotations

import json

from app.repositories.base import _rows, _run, now


def add_voice_log(device_id: int | None, transcript: str, intent_type: str, action: dict, response_text: str) -> int:
    return _run(
        """INSERT INTO voice_audit_log (device_id, timestamp, transcript, intent_type, action_json, response_text)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (device_id, now(), transcript, intent_type, json.dumps(action), response_text),
    )


def list_voice_log(device_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM voice_audit_log WHERE device_id = ? ORDER BY id DESC LIMIT 50", (device_id,))
    for row in rows:
        row["action"] = json.loads(row.pop("action_json") or "{}")
    return rows


def get_voice_log(audit_id: int) -> dict | None:
    rows = _rows("SELECT * FROM voice_audit_log WHERE id = ?", (audit_id,))
    if not rows:
        return None
    row = rows[0]
    row["action"] = json.loads(row.pop("action_json") or "{}")
    return row


def set_setting(key: str, value: str) -> None:
    _run(
        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def all_settings() -> dict[str, str]:
    rows = _rows("SELECT key, value FROM settings")
    return {row["key"]: row["value"] for row in rows}
