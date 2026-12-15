"""Devices, vehicle profiles, specs, maintenance notes, and queries."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import db
from app.routers.common import (
    _device_or_404,
    _figure_payload,
    _manuals_payload,
    _remove_device_files,
)
from app.services.extensions.obd import manager
from app.services.extensions.obd_simulator import SCENARIOS
from app.services.manual_service import manual_path
from app.services.query_service import search

router = APIRouter()


class DeviceIn(BaseModel):
    name: str
    kind: str = "vehicle"
    year: int | None = None
    make: str | None = None
    model: str | None = None
    engine_code: str | None = None
    notes: str = ""
    model3d_id: str | None = None


class DevicePatch(BaseModel):
    name: str | None = None
    kind: str | None = None
    year: int | None = None
    make: str | None = None
    model: str | None = None
    engine_code: str | None = None
    notes: str | None = None
    model3d_id: str | None = None
    custom_model: str | None = None


class VehicleIn(BaseModel):
    year: int | None = None
    make: str | None = None
    model: str | None = None
    engine_code: str | None = None
    vin: str | None = None
    profile: dict = Field(default_factory=dict)


class QueryIn(BaseModel):
    question: str


class MaintenanceIn(BaseModel):
    note: str
    mesh_name: str | None = None


@router.post("/api/demo/seed")
def demo_seed():
    from scripts.seed_demo import seed_demo

    return seed_demo()


@router.get("/api/devices")
def api_devices():
    return db.list_devices()


@router.post("/api/devices")
def api_create_device(body: DeviceIn):
    return db.create_device(**body.model_dump())


@router.get("/api/devices/{device_id}")
def api_device(device_id: int):
    device = _device_or_404(device_id)
    return {
        "device": device,
        "vehicle": db.get_vehicle(device_id),
        "manuals": _manuals_payload(device_id),
        "specs": db.list_specs(device_id),
        "figures": [_figure_payload(figure) for figure in db.list_figures(device_id)],
        "telemetry": manager.get(device_id).state() if manager.get(device_id) else {"running": False, "scenarios": SCENARIOS},
    }


@router.patch("/api/devices/{device_id}")
def api_patch_device(device_id: int, body: DevicePatch):
    _device_or_404(device_id)
    return db.update_device(device_id, body.model_dump(exclude_none=True))


@router.delete("/api/devices/{device_id}")
async def api_delete_device(device_id: int):
    _device_or_404(device_id)
    await manager.stop(device_id)
    audio_ids = db.delete_device(device_id)
    _remove_device_files(device_id, audio_ids)
    return {"ok": True}


@router.get("/api/devices/{device_id}/vehicle")
def api_vehicle(device_id: int):
    _device_or_404(device_id)
    return db.get_vehicle(device_id) or {}


@router.put("/api/devices/{device_id}/vehicle")
def api_put_vehicle(device_id: int, body: VehicleIn):
    _device_or_404(device_id)
    return db.upsert_vehicle(device_id, body.model_dump())


@router.get("/api/devices/{device_id}/specs")
def api_specs(device_id: int):
    _device_or_404(device_id)
    return db.list_specs(device_id)


@router.post("/api/devices/{device_id}/specs/extract")
def api_extract_specs(device_id: int):
    _device_or_404(device_id)
    from app.services.spec_service import extract_spec_candidates, store_candidates

    count = 0
    for manual in db.list_manuals(device_id):
        path = manual_path(manual)
        if not path.exists():
            continue
        from app.services.manual_service import extract_pages

        for number, text in extract_pages(path):
            count += store_candidates(device_id, manual["id"], extract_spec_candidates(text, number), 0)
    return {"extracted": count, "specs": db.list_specs(device_id)}


@router.post("/api/specs/{spec_id}/verify")
def api_verify_spec(spec_id: int, verified: bool = True):
    spec = db.verify_spec(spec_id, verified)
    if not spec:
        raise HTTPException(status_code=404, detail="Spec not found")
    return spec


@router.post("/api/devices/{device_id}/query")
def api_query(device_id: int, body: QueryIn):
    _device_or_404(device_id)
    return {"results": search(device_id, body.question, limit=6)}


@router.post("/api/devices/{device_id}/maintenance")
def api_maintenance(device_id: int, body: MaintenanceIn):
    _device_or_404(device_id)
    return db.add_maintenance(device_id, body.note, body.mesh_name)
