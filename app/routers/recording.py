"""Telemetry recording and replay routes for T.I.M."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app import db
from app.services.extensions import telemetry_recording
from app.services.extensions.obd import manager

router = APIRouter()


class ReplayIn(BaseModel):
    recording_id: int
    speed: float = 1.0
    start_s: float = 0.0


def _device_or_404(device_id: int) -> dict:
    device = db.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


@router.post("/api/devices/{device_id}/telemetry/record/start")
async def api_record_start(device_id: int, label: str = ""):
    _device_or_404(device_id)
    session = manager.get(device_id)
    if session is None or not session.running:
        raise HTTPException(status_code=409, detail="Start telemetry before recording")
    try:
        return telemetry_recording.start_recording(
            device_id,
            session_id=session.session_id,
            source_mode=session.mode,
            label=label,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/devices/{device_id}/telemetry/record/stop")
async def api_record_stop(device_id: int):
    _device_or_404(device_id)
    result = telemetry_recording.stop_recording(device_id)
    if result is None:
        raise HTTPException(status_code=409, detail="No recording is running for this device")
    return result


@router.get("/api/devices/{device_id}/telemetry/recordings")
async def api_recordings(device_id: int):
    _device_or_404(device_id)
    return {"recordings": telemetry_recording.list_recordings(device_id)}


@router.get("/api/recordings/{recording_id}/samples")
async def api_recording_samples(
    recording_id: int,
    start_s: float | None = None,
    end_s: float | None = None,
    limit: int = telemetry_recording.MAX_SAMPLE_PAYLOAD,
):
    recording = telemetry_recording.get_recording(recording_id)
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")
    samples = telemetry_recording.get_samples(recording_id, start_s=start_s, end_s=end_s, limit=limit)
    return {"recording_id": recording_id, "samples": samples}


@router.post("/api/devices/{device_id}/telemetry/replay")
async def api_replay(device_id: int, body: ReplayIn):
    _device_or_404(device_id)
    if body.speed <= 0 or body.speed > 8:
        raise HTTPException(status_code=400, detail="Speed must be greater than 0 and at most 8")
    if body.start_s < 0:
        raise HTTPException(status_code=400, detail="start_s must be 0 or more")
    try:
        session = await manager.start_replay(
            device_id,
            body.recording_id,
            speed=body.speed,
            start_s=body.start_s,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "recording_id": body.recording_id, "speed": body.speed, "state": session.state()}
