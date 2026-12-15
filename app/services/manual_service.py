"""Telemetry and Interface Module (T.I.M.) — PDF manual ingest."""

from __future__ import annotations

import hashlib
from pathlib import Path

from pypdf import PdfReader

from app import db
from app.config import settings
from app.services import query_service
from app.services.query_service import index_pages
from app.services.spec_service import extract_spec_candidates, store_candidates


def extract_pages(path: Path) -> list[tuple[int, str]]:
    reader = PdfReader(str(path))
    pages: list[tuple[int, str]] = []
    for index, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        pages.append((index, text))
    return pages


def ingest_pdf(device_id: int, filename: str, data: bytes) -> dict:
    if not filename.lower().endswith(".pdf"):
        raise ValueError("Service manuals must be PDF files.")
    if not db.get_device(device_id):
        raise ValueError("Device not found.")
    manual_id = db.add_manual(device_id, filename, f"{device_id}-{filename}", 0, hashlib.sha256(data).hexdigest())
    folder = settings.upload_dir / str(device_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{manual_id}.pdf"
    path.write_bytes(data)
    db.update_device(device_id, {})
    _run_path_update(manual_id, path.name)
    pages = extract_pages(path)
    db.replace_pages(manual_id, pages)
    db.update_manual_pages(manual_id, len(pages))
    index_pages(device_id, manual_id, pages)
    query_service.reset_caches()
    candidates = []
    for number, text in pages:
        for spec in extract_spec_candidates(text, number):
            candidates.append(spec)
    store_candidates(device_id, manual_id, candidates, verified=0)
    manual = db.get_manual(manual_id)
    manual["path"] = str(path)
    return manual


def _run_path_update(manual_id: int, stored_name: str) -> None:
    from app.db import _run

    _run("UPDATE manuals SET stored_name = ? WHERE id = ?", (stored_name, manual_id))


def manual_path(manual: dict) -> Path:
    return settings.upload_dir / str(manual["device_id"]) / manual["stored_name"]


def find_pages(device_id: int, manual_id: int, query: str, limit: int = 5) -> list[dict]:
    """Hybrid search restricted to one manual. Each hit has page, section, and snippet."""
    hits = query_service.search(device_id, query, limit=max(limit * 3, limit))
    return [item for item in hits if item.get("manual_id") == manual_id][:limit]
