"""Diagram annotation routes. Registered by app.main in the merged build."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import db
from app.services import annotation_service

router = APIRouter(tags=["annotations"])


class AnnotationIn(BaseModel):
    page_index: int = Field(ge=0)
    x: float
    y: float
    kind: str = "note"
    text: str = ""


@router.get("/api/figures/{figure_id}/annotations")
def api_annotations(figure_id: int):
    if not db.get_figure(figure_id):
        raise HTTPException(status_code=404, detail="Figure not found")
    return {"annotations": annotation_service.list_annotations(figure_id)}


@router.post("/api/figures/{figure_id}/annotations", status_code=201)
def api_add_annotation(figure_id: int, body: AnnotationIn):
    figure = db.get_figure(figure_id)
    if not figure:
        raise HTTPException(status_code=404, detail="Figure not found")
    if body.kind not in annotation_service.KINDS:
        raise HTTPException(status_code=400, detail="Kind must be torque, part, or note")
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Add text for the pin")
    if len(text) > annotation_service.MAX_TEXT:
        raise HTTPException(status_code=400, detail="Pin text is too long")
    if not (0.0 <= body.x <= 1.0 and 0.0 <= body.y <= 1.0):
        raise HTTPException(status_code=400, detail="Pin position must be between 0 and 1")
    manual = db.get_manual(figure["manual_id"])
    if manual and manual.get("page_count") and body.page_index >= manual["page_count"]:
        raise HTTPException(status_code=400, detail="Page is outside the manual")
    return annotation_service.add_annotation(figure_id, body.page_index, body.x, body.y, body.kind, text)


@router.delete("/api/annotations/{annotation_id}")
def api_delete_annotation(annotation_id: int):
    if not annotation_service.delete_annotation(annotation_id):
        raise HTTPException(status_code=404, detail="Annotation not found")
    return {"ok": True}
