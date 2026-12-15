"""Saved diagrams (figures) and legacy model files."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app import db
from app.config import settings
from app.routers.common import _device_or_404, _figure_payload

router = APIRouter()


class FigureIn(BaseModel):
    manual_id: int
    title: str = "Diagram"
    page_index: int = 0
    printed_page: str | None = None
    crop: dict = Field(default_factory=dict)
    legend: list[dict] = Field(default_factory=list)
    notes: str = ""


class FigurePatch(BaseModel):
    title: str | None = None
    page_index: int | None = None
    printed_page: str | None = None
    crop: dict | None = None
    legend: list[dict] | None = None
    notes: str | None = None


@router.get("/api/devices/{device_id}/figures")
def api_figures(device_id: int):
    _device_or_404(device_id)
    return [_figure_payload(figure) for figure in db.list_figures(device_id)]


@router.post("/api/devices/{device_id}/figures")
def api_add_figure(device_id: int, body: FigureIn):
    _device_or_404(device_id)
    manual = db.get_manual(body.manual_id)
    if not manual or manual["device_id"] != device_id:
        raise HTTPException(status_code=400, detail="That manual does not belong to this device")
    if manual["page_count"] and not 0 <= body.page_index < manual["page_count"]:
        raise HTTPException(status_code=400, detail="That page is outside the manual")
    figure = db.add_figure(
        device_id,
        manual["id"],
        body.title,
        body.page_index,
        body.printed_page,
        body.crop,
        body.legend,
        body.notes,
    )
    return _figure_payload(figure)


@router.get("/api/figures/{figure_id}")
def api_figure(figure_id: int):
    figure = db.get_figure(figure_id)
    if not figure:
        raise HTTPException(status_code=404, detail="Figure not found")
    return _figure_payload(figure)


@router.patch("/api/figures/{figure_id}")
def api_patch_figure(figure_id: int, body: FigurePatch):
    figure = db.get_figure(figure_id)
    if not figure:
        raise HTTPException(status_code=404, detail="Figure not found")
    fields = body.model_dump(exclude_none=True)
    if "page_index" in fields:
        manual = db.get_manual(figure["manual_id"])
        if manual and manual["page_count"] and not 0 <= int(fields["page_index"]) < manual["page_count"]:
            raise HTTPException(status_code=400, detail="That page is outside the manual")
    return _figure_payload(db.update_figure(figure_id, fields))


@router.delete("/api/figures/{figure_id}")
def api_delete_figure(figure_id: int):
    if not db.get_figure(figure_id):
        raise HTTPException(status_code=404, detail="Figure not found")
    db.delete_figure(figure_id)
    return {"ok": True}


@router.get("/api/devices/{device_id}/models3d/{filename}")
def api_model_file(device_id: int, filename: str):
    _device_or_404(device_id)
    safe = Path(filename).name
    path = settings.model_dir / str(device_id) / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="Model not found")
    media = "model/gltf+json" if safe.endswith(".gltf") else "model/gltf-binary"
    return FileResponse(path, media_type=media, filename=safe)
