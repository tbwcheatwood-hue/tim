"""Service manuals, their pages, and their text."""

from __future__ import annotations

from app.repositories.base import _connect, _lock, _rows, _run, now


def add_manual(device_id: int, filename: str, stored_name: str, page_count: int = 0, sha256: str | None = None) -> int:
    return _run(
        "INSERT INTO manuals (device_id, filename, stored_name, page_count, sha256, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (device_id, filename, stored_name, page_count, sha256, now()),
    )


def set_manual_file(manual_id: int, stored_name: str, page_count: int, sha256: str | None) -> None:
    _run(
        "UPDATE manuals SET stored_name = ?, page_count = ?, sha256 = ? WHERE id = ?",
        (stored_name, page_count, sha256, manual_id),
    )


def update_manual_pages(manual_id: int, page_count: int) -> None:
    _run("UPDATE manuals SET page_count = ? WHERE id = ?", (page_count, manual_id))


def delete_manual(manual_id: int) -> None:
    """Remove a manual with its pages, search chunks, and saved figures.

    Specs that used the manual keep their values, but lose the source page and
    show as unverified, so nothing the user typed or verified is lost.
    """
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                "UPDATE specs SET manual_id = NULL, source_page = NULL, verified = 0 WHERE manual_id = ?",
                (manual_id,),
            )
            conn.execute("DELETE FROM chunks WHERE manual_id = ?", (manual_id,))
            conn.execute("DELETE FROM manuals WHERE id = ?", (manual_id,))
            conn.commit()
        finally:
            conn.close()


def list_manuals(device_id: int) -> list[dict]:
    return _rows("SELECT * FROM manuals WHERE device_id = ? ORDER BY id", (device_id,))


def get_manual(manual_id: int) -> dict | None:
    rows = _rows("SELECT * FROM manuals WHERE id = ?", (manual_id,))
    return rows[0] if rows else None


def replace_pages(manual_id: int, pages: list[tuple[int, str]]) -> None:
    with _lock:
        conn = _connect()
        try:
            conn.execute("DELETE FROM manual_pages WHERE manual_id = ?", (manual_id,))
            conn.executemany(
                "INSERT INTO manual_pages (manual_id, page_num, text) VALUES (?, ?, ?)",
                [(manual_id, num, text) for num, text in pages],
            )
            conn.commit()
        finally:
            conn.close()


def get_page(manual_id: int, page_num: int) -> dict | None:
    rows = _rows("SELECT * FROM manual_pages WHERE manual_id = ? AND page_num = ?", (manual_id, page_num))
    return rows[0] if rows else None
