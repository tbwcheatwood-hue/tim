"""Saved diagrams (figures), their crops, and legend links."""

from __future__ import annotations

import json
from typing import Any

from app.repositories.base import _rows, _run, now

DEFAULT_CROP = {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}


def _clean_crop(crop: dict | None) -> dict:
    """Crop is a fraction of the page, so it survives any zoom or screen size."""
    source = crop or {}
    try:
        x = float(source.get("x", 0.0))
        y = float(source.get("y", 0.0))
        w = float(source.get("w", 1.0))
        h = float(source.get("h", 1.0))
    except (TypeError, ValueError):
        return dict(DEFAULT_CROP)
    x = max(0.0, min(1.0, x))
    y = max(0.0, min(1.0, y))
    w = max(0.001, min(1.0 - x, w))
    h = max(0.001, min(1.0 - y, h))
    return {"x": round(x, 5), "y": round(y, 5), "w": round(w, 5), "h": round(h, 5)}


def _clean_legend(legend: list | None) -> list[dict]:
    entries: list[dict] = []
    for item in legend or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        entry = str(item.get("entry") or "").strip()
        part_number = str(item.get("part_number") or "").strip()
        if not (label or entry or part_number):
            continue
        entries.append({"label": label, "entry": entry, "part_number": part_number})
    return entries


def _figure_row(row: dict) -> dict:
    row["crop"] = json.loads(row.pop("crop_json") or "{}") or dict(DEFAULT_CROP)
    row["legend"] = json.loads(row.pop("legend_json") or "[]")
    return row


def add_figure(
    device_id: int,
    manual_id: int,
    title: str,
    page_index: int,
    printed_page: str | None = None,
    crop: dict | None = None,
    legend: list | None = None,
    notes: str = "",
) -> dict:
    stamp = now()
    figure_id = _run(
        """INSERT INTO figures
           (device_id, manual_id, title, page_index, printed_page, crop_json, legend_json, notes, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            device_id,
            manual_id,
            title.strip() or "Diagram",
            max(0, int(page_index)),
            (printed_page or "").strip() or None,
            json.dumps(_clean_crop(crop)),
            json.dumps(_clean_legend(legend)),
            notes or "",
            stamp,
            stamp,
        ),
    )
    return get_figure(figure_id)


def list_figures(device_id: int) -> list[dict]:
    rows = _rows("SELECT * FROM figures WHERE device_id = ? ORDER BY id DESC", (device_id,))
    return [_figure_row(row) for row in rows]


def get_figure(figure_id: int) -> dict | None:
    rows = _rows("SELECT * FROM figures WHERE id = ?", (figure_id,))
    return _figure_row(rows[0]) if rows else None


def update_figure(figure_id: int, fields: dict) -> dict | None:
    sets: list[str] = []
    params: list[Any] = []
    if "title" in fields and fields["title"] is not None:
        sets.append("title = ?")
        params.append(str(fields["title"]).strip() or "Diagram")
    if "page_index" in fields and fields["page_index"] is not None:
        sets.append("page_index = ?")
        params.append(max(0, int(fields["page_index"])))
    if "printed_page" in fields:
        sets.append("printed_page = ?")
        params.append((str(fields["printed_page"]).strip() or None) if fields["printed_page"] is not None else None)
    if "crop" in fields and fields["crop"] is not None:
        sets.append("crop_json = ?")
        params.append(json.dumps(_clean_crop(fields["crop"])))
    if "legend" in fields and fields["legend"] is not None:
        sets.append("legend_json = ?")
        params.append(json.dumps(_clean_legend(fields["legend"])))
    if "notes" in fields and fields["notes"] is not None:
        sets.append("notes = ?")
        params.append(str(fields["notes"]))
    if sets:
        sets.append("updated_at = ?")
        params.append(now())
        params.append(figure_id)
        _run(f"UPDATE figures SET {', '.join(sets)} WHERE id = ?", tuple(params))
    return get_figure(figure_id)


def delete_figure(figure_id: int) -> None:
    _run("DELETE FROM figures WHERE id = ?", (figure_id,))


def clamp_figures(device_id: int, manual_id: int, page_count: int) -> int:
    """A shorter replacement PDF moves saved figures back inside the file."""
    if page_count <= 0:
        return 0
    rows = _rows(
        "SELECT id FROM figures WHERE device_id = ? AND manual_id = ? AND page_index >= ?",
        (device_id, manual_id, page_count),
    )
    for row in rows:
        _run("UPDATE figures SET page_index = ?, updated_at = ? WHERE id = ?", (page_count - 1, now(), row["id"]))
    return len(rows)
