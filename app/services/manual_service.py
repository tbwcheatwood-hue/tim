"""Telemetry and Interface Module (T.I.M.) — PDF manual ingest and page indexing.

Every page is stored with the section heading that was current when it was
printed, so a BM25 hit can be cited as "page 42, Cylinder Head" instead of a
bare page number. Specs extracted from the same pass keep the exact page they
came from.
"""

from __future__ import annotations

import re
from pathlib import Path

from pypdf import PdfReader

from app import db
from app.config import settings
from app.services.query_service import index_pages
from app.services.spec_service import extract_spec_candidates, store_candidates

# "3.2 Fuel System", "Section 4.1 - Cooling", "7.0 Brakes"
_NUMBERED = re.compile(r"^(?:section\s+)?\d+(?:\.\d+)*\.?\s+\S")
_HEADING_LIMIT = 70
_HEADING_WORDS = 8


def extract_pages(path: Path) -> list[tuple[int, str]]:
    reader = PdfReader(str(path))
    pages: list[tuple[int, str]] = []
    for index, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        pages.append((index, text))
    return pages


def _is_title_case(line: str) -> bool:
    words = [word for word in line.split() if any(char.isalpha() for char in word)]
    if not words:
        return False
    if len(words) == 1:
        # A lone capitalised word ("Troubleshooting", "Specifications") is a
        # section label in virtually every printed manual; a sentence fragment
        # of that shape is not, because it would end in a full stop.
        word = words[0]
        return len(word) >= 4 and word.isalpha() and word[:1].isupper() and word[1:].islower()
    return all(word[:1].isupper() for word in words)


def _looks_like_heading(line: str) -> bool:
    text = re.sub(r"\s+", " ", line).strip()
    if not text or len(text) < 2 or len(text) > _HEADING_LIMIT:
        return False
    if len(text.split()) > _HEADING_WORDS:
        return False
    if text.endswith("."):
        return False
    if sum(char.isdigit() for char in text) > len(text) / 2:
        return False
    letters = [char for char in text if char.isalpha()]
    if len(letters) < 2 or len(letters) < len(text) * 0.35:
        return False
    if _NUMBERED.match(text):
        return True
    if text.isupper():
        return True
    return _is_title_case(text)


def _page_heading(text: str) -> str:
    """The first heading-shaped line of a page, or '' when the page has none."""
    for line in (text or "").splitlines():
        if _looks_like_heading(line):
            return re.sub(r"\s+", " ", line).strip().rstrip(":")
    return ""


def detect_section_headings(pages: list[tuple[int, str]]) -> list[dict]:
    """Pairs each page with its heading, carrying the last one forward.

    A page with no heading of its own inherits the most recent heading, which is
    what a printed manual means: the section runs until the next heading.
    """
    detected: list[dict] = []
    current = ""
    for page_num, text in pages:
        heading = _page_heading(text or "")
        if heading:
            current = heading
        detected.append({
            "page_num": int(page_num),
            "text": text or "",
            "section_heading": heading or current,
        })
    return detected


def ingest_pdf(device_id: int, filename: str, data: bytes) -> dict:
    """Stores one service manual and indexes its pages.

    Every failure raises ``ValueError`` with a sentence the UI can show, and a
    manual that cannot be parsed leaves no row and no file behind.
    """
    safe_name = Path(filename or "manual.pdf").name or "manual.pdf"
    if not safe_name.lower().endswith(".pdf"):
        raise ValueError("Service manuals must be PDF files.")
    if not data:
        raise ValueError("The PDF file was empty.")
    if len(data) > settings.max_pdf_bytes:
        raise ValueError("That PDF is larger than the upload limit.")
    if not db.get_device(device_id):
        raise ValueError("Device not found.")
    manual_id = db.add_manual(device_id, safe_name, f"{device_id}-{safe_name}", 0)
    folder = settings.upload_dir / str(device_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{manual_id}.pdf"
    try:
        path.write_bytes(data)
        _run_path_update(manual_id, path.name)
        pages = extract_pages(path)
    except Exception as exc:  # pypdf raises its own error classes here
        db.delete_manual(manual_id)
        path.unlink(missing_ok=True)
        raise ValueError("That file could not be read as a PDF.") from exc
    headed = detect_section_headings(pages)
    db.replace_pages(manual_id, headed)
    db.update_manual_pages(manual_id, len(headed))
    index_pages(device_id, manual_id, [(item["page_num"], item["text"]) for item in headed])

    # Structured spec sheet (torque, fluids) with exact page references.
    from app.services.spec_service import extract_specs_from_pages

    spec_rows = extract_specs_from_pages(device_id, manual_id, headed)

    # Legacy free-text extraction rows: older screens and tests read these.
    candidates = []
    for number, text in pages:
        for spec in extract_spec_candidates(text, number):
            candidates.append(spec)
    store_candidates(device_id, manual_id, candidates, verified=0)

    manual = db.get_manual(manual_id)
    manual["path"] = str(path)
    manual["section_headings"] = sum(1 for item in headed if item["section_heading"])
    manual["spec_sheet_rows"] = len(spec_rows)
    return manual


def reindex_manual(manual_id: int) -> dict:
    """Re-reads one stored PDF: pages, headings, search chunks and spec sheet."""
    manual = db.get_manual(manual_id)
    if not manual:
        return {"manuals": 0, "pages": 0, "specs": 0, "fts": False}
    path = manual_path(manual)
    if not path.exists():
        raise ValueError("The manual file is missing from the data directory.")
    pages = extract_pages(path)
    headed = detect_section_headings(pages)
    db.replace_pages(manual_id, headed)
    db.update_manual_pages(manual_id, len(headed))
    index_pages(manual["device_id"], manual_id, [(item["page_num"], item["text"]) for item in headed])
    from app.services.spec_service import extract_specs_from_pages

    spec_rows = extract_specs_from_pages(manual["device_id"], manual_id, headed)
    candidates = []
    for number, text in pages:
        for spec in extract_spec_candidates(text, number):
            candidates.append(spec)
    store_candidates(manual["device_id"], manual_id, candidates, verified=0)
    return {
        "manuals": 1,
        "pages": len(headed),
        "specs": len(spec_rows),
        "fts": db.has_fts5(),
    }


def reindex_device(device_id: int) -> dict:
    """Re-reads every stored manual of one vehicle, then rebuilds the FTS index."""
    totals = {"manuals": 0, "pages": 0, "specs": 0, "fts": False, "errors": []}
    for manual in db.list_manuals(device_id):
        try:
            result = reindex_manual(manual["id"])
        except ValueError as exc:
            totals["errors"].append({"manual_id": manual["id"], "error": str(exc)})
            continue
        totals["manuals"] += result["manuals"]
        totals["pages"] += result["pages"]
        totals["specs"] += result["specs"]
        totals["fts"] = result["fts"]
    totals["fts_pages"] = db.rebuild_manual_fts()
    return totals


def _run_path_update(manual_id: int, stored_name: str) -> None:
    from app.db import _run

    _run("UPDATE manuals SET stored_name = ? WHERE id = ?", (stored_name, manual_id))


def manual_path(manual: dict) -> Path:
    """Absolute path of one stored PDF, confined to its device folder."""
    base = (settings.upload_dir / str(manual["device_id"])).resolve()
    path = (base / Path(str(manual.get("stored_name") or "")).name).resolve()
    if path.parent != base:
        raise ValueError("The stored manual path is not inside the data directory.")
    return path
