"""HTML pages: library, device workspace, viewer, and the service worker file."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, RedirectResponse

from app import db
from app.config import settings
from app.routers.common import _device_or_404, _figure_payload, _manuals_payload, templates
from app.services.extensions.obd_simulator import SCENARIOS

router = APIRouter()


@router.get("/")
def home(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {"devices": db.list_devices(), "app_name": settings.app_name, "app_short": settings.app_short},
    )


@router.get("/devices/{device_id}")
def device_page(request: Request, device_id: int, hud: int = 0, tab: str = "parts"):
    device = _device_or_404(device_id)
    if hud:
        # The old shop-floor HUD link now opens Parts & Diagrams.
        return RedirectResponse(url=f"/devices/{device_id}", status_code=307)
    return templates.TemplateResponse(
        request,
        "device.html",
        {
            "device": device,
            "vehicle": db.get_vehicle(device_id),
            "manuals": _manuals_payload(device_id),
            "figures": [_figure_payload(figure) for figure in db.list_figures(device_id)],
            "specs": db.list_specs(device_id),
            "app_name": settings.app_name,
            "app_short": settings.app_short,
            "tab": "diagnostics" if tab == "diagnostics" else "parts",
            "scenarios": SCENARIOS,
        },
    )


@router.get("/devices/{device_id}/hud")
def legacy_hud(device_id: int):
    _device_or_404(device_id)
    return RedirectResponse(url=f"/devices/{device_id}", status_code=307)


@router.get("/viewer/{device_id}")
def viewer_page(request: Request, device_id: int, page: int = 1, manual_id: int | None = None):
    device = _device_or_404(device_id)
    manuals = db.list_manuals(device_id)
    return templates.TemplateResponse(
        request,
        "viewer.html",
        {
            "device": device,
            "manuals": manuals,
            "page": page,
            "manual_id": manual_id or (manuals[0]["id"] if manuals else None),
            "app_name": settings.app_name,
        },
    )


@router.get("/sw.js")
def service_worker():
    path = settings.static_dir / "sw.js"
    return FileResponse(path, media_type="application/javascript")
