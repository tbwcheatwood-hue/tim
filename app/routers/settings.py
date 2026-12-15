"""Settings, health, and data backup/restore routes."""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from app import db
from app.config import settings
from app.routers.common import templates
from app.services import backup_service
from app.services.extensions.obd import manager
from app.services.features import probe

router = APIRouter()


class SettingsIn(BaseModel):
    whisper_model: str | None = None
    tts_engine: str | None = None
    llm_base_url: str | None = None
    ollama_url: str | None = None
    obd_port: str | None = None
    obd_baud: str | None = None
    obd_host: str | None = None
    obd_tcp_port: str | None = None


@router.get("/settings")
def settings_page(request: Request):
    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            "app_name": settings.app_name,
            "settings": db.all_settings(),
            "features": probe(),
            "data_dir": str(settings.data_dir),
            "counts": backup_service.data_counts(),
        },
    )


@router.get("/api/backup")
def api_backup():
    """One zip with the database, manuals, figures, specs, and snapshots."""
    target, _manifest = backup_service.write_backup_file()
    return FileResponse(
        target,
        media_type="application/zip",
        filename=backup_service.backup_filename(),
        background=BackgroundTask(target.unlink, missing_ok=True),
    )


@router.post("/api/backup/restore")
async def api_backup_restore(file: UploadFile = File(...)):
    """Replace all local T.I.M. data with the contents of a backup zip."""
    for device_id in list(manager.sessions):
        await manager.stop(device_id)
    handle, name = tempfile.mkstemp(prefix="tim-restore-", suffix=".zip")
    path = Path(name)
    try:
        with os.fdopen(handle, "wb") as out:
            while chunk := await file.read(1024 * 1024):
                out.write(chunk)
        try:
            return await asyncio.to_thread(backup_service.restore_backup, path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        path.unlink(missing_ok=True)


@router.get("/api/health")
def health():
    return {"ok": True, "name": settings.app_name, "short": settings.app_short}


@router.get("/api/features")
def features():
    return probe()


@router.get("/api/settings")
def get_settings():
    return db.all_settings()


@router.put("/api/settings")
def put_settings(body: SettingsIn):
    allowed = {"tiny.en", "base.en", "small.en"}
    for key, value in body.model_dump(exclude_none=True).items():
        if key == "whisper_model" and value not in allowed:
            raise HTTPException(status_code=400, detail="Whisper model must be tiny.en, base.en, or small.en")
        if key == "tts_engine" and value not in {"auto", "piper", "kokoro", "espeak", "synth"}:
            raise HTTPException(status_code=400, detail="Unknown TTS engine")
        db.set_setting(key, str(value))
    return db.all_settings()
