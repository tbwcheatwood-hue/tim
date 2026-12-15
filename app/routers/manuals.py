"""Service manuals: upload, file, relink, delete, and page/legend lookup."""

from __future__ import annotations

import asyncio
import hashlib
from io import BytesIO

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pypdf import PdfReader

from app import db
from app.routers.common import (
    _device_or_404,
    _main_module,
    _manual_payload,
    _manuals_payload,
)
from app.services.manual_service import manual_path
from app.services.query_service import index_pages, search

router = APIRouter()

CAPTION_WORDS = ("exploded", "figure", "diagram", "illustration", "assembly", "view")


@router.get("/api/devices/{device_id}/manuals")
def api_manuals(device_id: int):
    _device_or_404(device_id)
    return _manuals_payload(device_id)


@router.post("/api/devices/{device_id}/manuals")
async def api_upload_manual(device_id: int, file: UploadFile = File(...)):
    _device_or_404(device_id)
    data = await file.read()
    try:
        # Parsing and indexing a large PDF must not stall telemetry or other routes.
        return await asyncio.to_thread(_main_module().ingest_pdf, device_id, file.filename or "manual.pdf", data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/manuals/{manual_id}/file")
def api_manual_file(manual_id: int):
    manual = db.get_manual(manual_id)
    if not manual:
        raise HTTPException(status_code=404, detail="Manual not found")
    path = manual_path(manual)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Manual file is missing")
    return FileResponse(path, media_type="application/pdf", filename=manual["filename"])


@router.get("/api/devices/{device_id}/pages/suggest")
def api_suggest_pages(device_id: int, q: str = "", manual_id: int | None = None, limit: int = 8):
    """Candidate pages from captions and searchable text. The user confirms the page."""
    _device_or_404(device_id)
    query = (q or "").strip() or "exploded view figure diagram"
    suggestions: list[dict] = []
    seen: set[tuple[int, int]] = set()
    for item in search(device_id, query, limit=max(12, limit * 4)):
        if manual_id and item["manual_id"] != manual_id:
            continue
        key = (item["manual_id"], item["page_num"])
        if key in seen:
            continue
        seen.add(key)
        text = " ".join((item["text"] or "").split())
        caption = any(word in text.lower() for word in CAPTION_WORDS)
        suggestions.append(
            {
                "manual_id": item["manual_id"],
                "page_index": max(0, item["page_num"] - 1),
                "page_num": item["page_num"],
                "snippet": text[:220],
                "score": item["score"],
                "reason": "Caption or figure text" if caption else "Text match",
            }
        )
        if len(suggestions) >= limit:
            break
    return {"query": query, "suggestions": suggestions}


@router.get("/api/devices/{device_id}/legend")
def api_legend(device_id: int, q: str = "", manual_id: int | None = None, limit: int = 12):
    """Documented legend entries only. Nothing is invented for an undocumented callout."""
    _device_or_404(device_id)
    needle = (q or "").strip().lower()
    entries: list[dict] = []
    for spec in db.list_specs(device_id):
        if manual_id and spec.get("manual_id") != manual_id:
            continue
        haystack = f"{spec['name']} {spec.get('part_number') or ''}".lower()
        if needle and needle not in haystack:
            continue
        entries.append(
            {
                "label": spec["name"],
                "entry": f"{spec['name']}: {spec['value']} {spec.get('unit') or ''}".strip(),
                "part_number": spec.get("part_number") or "",
                "page_index": (spec["source_page"] - 1) if spec.get("source_page") else None,
                "source": "verified spec" if spec.get("verified") else "unverified spec",
            }
        )
    if needle:
        for item in search(device_id, needle, limit=limit):
            if manual_id and item["manual_id"] != manual_id:
                continue
            line = " ".join((item["text"] or "").split())[:160]
            entries.append(
                {
                    "label": line[:60],
                    "entry": line,
                    "part_number": "",
                    "page_index": max(0, item["page_num"] - 1),
                    "source": "manual text",
                }
            )
    return {"entries": entries[:limit]}


@router.get("/api/devices/{device_id}/manual-match")
def api_manual_match(device_id: int, q: str = ""):
    """A verified page link, or candidate pages when no verified match exists."""
    _device_or_404(device_id)
    needle = (q or "").strip().lower()
    for spec in db.list_specs(device_id):
        if not (spec.get("verified") and spec.get("source_page") and spec.get("manual_id")):
            continue
        name = spec["name"].lower()
        if not needle or needle in name or name in needle or needle.replace("_", " ") in name:
            manual = db.get_manual(spec["manual_id"])
            if not manual or manual["device_id"] != device_id or not manual_path(manual).exists():
                continue
            if manual["page_count"] and spec["source_page"] > manual["page_count"]:
                continue
            return {
                "match": {
                    "manual_id": spec["manual_id"],
                    "manual_filename": manual["filename"],
                    "page_index": max(0, spec["source_page"] - 1),
                    "label": spec["name"],
                    "part_number": spec.get("part_number"),
                },
                "suggestions": [],
            }
    return {"match": None, "suggestions": search(device_id, q or "exploded view", limit=5)}


def _relink_manual_sync(manual: dict, data: bytes, confirm_page_count: bool) -> dict:
    """Check and store a replacement PDF. Runs in a worker thread."""
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="The replacement must be a PDF file")
    try:
        count = len(PdfReader(BytesIO(data)).pages)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="The replacement PDF could not be read") from exc
    digest = hashlib.sha256(data).hexdigest()
    original = manual.get("sha256")
    # A manual saved before hashes were kept can only be checked by page count.
    matches = digest == original if original else count == manual["page_count"]
    if not matches and not confirm_page_count:
        if count != manual["page_count"]:
            detail = (
                f"The replacement has {count} pages. This manual has {manual['page_count']}. "
                "Confirm to replace it anyway."
            )
        else:
            detail = (
                "The replacement has the same page count but different content from the original manual. "
                "Confirm to replace it anyway."
            )
        raise HTTPException(status_code=409, detail=detail)
    path = manual_path(manual)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    pages = _main_module().extract_pages(path)
    db.replace_pages(manual["id"], pages)
    db.update_manual_pages(manual["id"], len(pages))
    index_pages(manual["device_id"], manual["id"], pages)
    db.set_manual_file(manual["id"], manual["stored_name"], len(pages), digest)
    adjusted = db.clamp_figures(manual["device_id"], manual["id"], len(pages))
    return {
        "manual": _manual_payload(db.get_manual(manual["id"])),
        "verified": matches,
        "page_count": len(pages),
        "expected_page_count": manual["page_count"],
        "adjusted_figures": adjusted,
    }


@router.post("/api/manuals/{manual_id}/relink")
async def api_relink_manual(manual_id: int, file: UploadFile = File(...), confirm_page_count: bool = False):
    """Put a replacement PDF in place of a missing one, and check it first."""
    manual = db.get_manual(manual_id)
    if not manual:
        raise HTTPException(status_code=404, detail="Manual not found")
    data = await file.read()
    return await asyncio.to_thread(_relink_manual_sync, manual, data, confirm_page_count)


@router.delete("/api/manuals/{manual_id}")
def api_delete_manual(manual_id: int):
    """Remove one manual with its saved diagrams and search pages."""
    manual = db.get_manual(manual_id)
    if not manual:
        raise HTTPException(status_code=404, detail="Manual not found")
    path = manual_path(manual)
    db.delete_manual(manual_id)
    path.unlink(missing_ok=True)
    return {"ok": True}
