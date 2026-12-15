"""Shared helpers for the domain routers."""

from __future__ import annotations

import shutil

from fastapi import HTTPException
from fastapi.templating import Jinja2Templates

from app import db
from app.config import settings
from app.services.manual_service import manual_path

templates = Jinja2Templates(directory=str(settings.template_dir))


def _main_module():
    """Look up app.main at call time so tests can monkeypatch helpers there."""
    from app import main

    return main


def _device_or_404(device_id: int) -> dict:
    device = db.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


def _manual_payload(manual: dict) -> dict:
    payload = dict(manual)
    payload["file_missing"] = not manual_path(manual).exists()
    return payload


def _manuals_payload(device_id: int) -> list[dict]:
    return [_manual_payload(manual) for manual in db.list_manuals(device_id)]


def _figure_payload(figure: dict) -> dict:
    manual = db.get_manual(figure["manual_id"])
    payload = dict(figure)
    payload["manual_filename"] = manual["filename"] if manual else None
    payload["manual_missing"] = bool(manual) and not manual_path(manual).exists()
    return payload


def _remove_device_files(device_id: int, audio_ids: list[int]) -> None:
    for folder in (settings.upload_dir / str(device_id), settings.model_dir / str(device_id)):
        shutil.rmtree(folder, ignore_errors=True)
    for audit_id in audio_ids:
        (settings.audio_dir / f"{audit_id}.wav").unlink(missing_ok=True)
