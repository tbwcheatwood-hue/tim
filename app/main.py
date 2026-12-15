"""Telemetry and Interface Module (T.I.M.) — application entrypoint.

This module builds the FastAPI app, wires the lifespan hooks, mounts the
static folder, and registers the domain routers from ``app/routers/``. Route
handlers live in the router modules. Names that used to be defined here stay
importable from this module for compatibility.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import db
from app.config import settings
from app.routers import register_routers
from app.routers.common import (
    _device_or_404,
    _figure_payload,
    _manual_payload,
    _manuals_payload,
    _remove_device_files,
    templates,
)
from app.routers.diagrams import FigureIn, FigurePatch
from app.routers.diagnostics import HostIn, ScenarioIn, TelemetryStart, VoiceText
from app.routers.manuals import CAPTION_WORDS, _relink_manual_sync
from app.routers.settings import SettingsIn
from app.routers.vehicles import DeviceIn, DevicePatch, MaintenanceIn, QueryIn, VehicleIn
from app.routers.ws import _handle_ws_message
from app.services import runtime
from app.services.extensions.obd import manager
from app.services.manual_service import extract_pages, ingest_pdf, manual_path
from app.services.query_service import index_pages, search

__all__ = [
    "CAPTION_WORDS",
    "DeviceIn",
    "DevicePatch",
    "FigureIn",
    "FigurePatch",
    "HostIn",
    "MaintenanceIn",
    "QueryIn",
    "ScenarioIn",
    "SettingsIn",
    "TelemetryStart",
    "VehicleIn",
    "VoiceText",
    "_device_or_404",
    "_figure_payload",
    "_handle_ws_message",
    "_manual_payload",
    "_manuals_payload",
    "_relink_manual_sync",
    "_remove_device_files",
    "app",
    "extract_pages",
    "index_pages",
    "ingest_pdf",
    "lifespan",
    "manual_path",
    "search",
    "templates",
]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    runtime.set_loop(asyncio.get_running_loop())
    yield
    manager.reset()


app = FastAPI(title=settings.app_name, lifespan=lifespan)
register_routers(app)
app.mount("/static", StaticFiles(directory=str(settings.static_dir)), name="static")
