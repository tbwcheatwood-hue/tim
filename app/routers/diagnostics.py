"""Live OBD-II telemetry, snapshots, DTCs, and voice commands."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app import db
from app.config import settings
from app.routers.common import _device_or_404
from app.services.dtc_dictionary import get_dtc, list_dtcs
from app.services.extensions.obd import manager
from app.services.extensions.obd_simulator import SCENARIOS
from app.services.extensions.voice import (
    handle_command,
    host_status,
    start_host_listener,
    stop_host_listener,
    transcribe_bytes,
)
from app.services.garage_bus import bus
from app.services.orchestrator import take_snapshot

router = APIRouter()


class TelemetryStart(BaseModel):
    mode: str = "simulator"
    scenario: str = "healthy_idle"
    port: str | None = None
    host: str | None = None
    tcp_port: int = 35000
    baud: int = 38400


class ScenarioIn(BaseModel):
    scenario: str


class VoiceText(BaseModel):
    text: str
    play_local: bool = False


class HostIn(BaseModel):
    enabled: bool
    device_id: int | None = None


@router.get("/api/dtc")
def all_dtc():
    return list_dtcs()


@router.get("/api/dtc/{code}")
def one_dtc(code: str):
    return get_dtc(code)


@router.get("/api/telemetry/scenarios")
def scenarios():
    return [{"id": key, "summary": value} for key, value in SCENARIOS.items()]


@router.post("/api/devices/{device_id}/telemetry/start")
async def api_telemetry_start(device_id: int, body: TelemetryStart):
    _device_or_404(device_id)
    if body.scenario not in SCENARIOS:
        raise HTTPException(status_code=400, detail="Unknown simulator scenario")
    if body.mode not in {"simulator", "serial", "rfcomm", "tcp", "auto"}:
        raise HTTPException(status_code=400, detail="Unknown telemetry mode")
    session = await manager.start(
        device_id,
        mode=body.mode,
        scenario=body.scenario,
        port=body.port,
        host=body.host,
        tcp_port=body.tcp_port,
        baud=body.baud,
    )
    return session.state()


@router.post("/api/devices/{device_id}/telemetry/stop")
async def api_telemetry_stop(device_id: int):
    _device_or_404(device_id)
    await manager.stop(device_id)
    return {"running": False}


@router.get("/api/devices/{device_id}/telemetry/state")
def api_telemetry_state(device_id: int):
    _device_or_404(device_id)
    session = manager.get(device_id)
    if session is None:
        return {"running": False, "scenarios": SCENARIOS, "latest": None}
    return session.state()


@router.post("/api/devices/{device_id}/telemetry/scenario")
async def api_scenario(device_id: int, body: ScenarioIn):
    _device_or_404(device_id)
    if body.scenario not in SCENARIOS:
        raise HTTPException(status_code=400, detail="Unknown simulator scenario")
    try:
        session = await manager.set_scenario(device_id, body.scenario)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return session.state()


@router.post("/api/devices/{device_id}/telemetry/clear")
async def api_clear(device_id: int):
    _device_or_404(device_id)
    try:
        session = await manager.clear_faults(device_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return session.state()


@router.post("/api/devices/{device_id}/telemetry/snapshot")
async def api_snapshot(device_id: int, trigger: str = "manual"):
    _device_or_404(device_id)
    return await take_snapshot(device_id, trigger)


@router.get("/api/devices/{device_id}/telemetry/snapshots")
def api_snapshots(device_id: int):
    _device_or_404(device_id)
    return db.list_snapshots(device_id)


@router.get("/api/devices/{device_id}/telemetry/sessions")
def api_sessions(device_id: int):
    _device_or_404(device_id)
    return db.list_sessions(device_id)


@router.post("/api/devices/{device_id}/voice/transcribe")
async def api_transcribe(device_id: int, file: UploadFile = File(...), play_local: bool = False):
    _device_or_404(device_id)
    await bus.publish(device_id, {"type": "voice_state", "state": "transcribing", "device_id": device_id})
    data = await file.read()
    suffix = Path(file.filename or "audio.webm").suffix or ".webm"
    heard = transcribe_bytes(data, suffix)
    command = None
    if heard.get("transcript"):
        command = await handle_command(device_id, heard["transcript"], play_local=play_local)
    else:
        await bus.publish(device_id, {"type": "voice_state", "state": "idle", "device_id": device_id})
    return {**heard, "command": command}


@router.post("/api/devices/{device_id}/voice/command")
async def api_voice_command(device_id: int, body: VoiceText):
    _device_or_404(device_id)
    return await handle_command(device_id, body.text, play_local=body.play_local)


@router.get("/api/devices/{device_id}/voice/log")
def api_voice_log(device_id: int):
    _device_or_404(device_id)
    return db.list_voice_log(device_id)


@router.get("/api/voice/audio/{audit_id}")
def api_voice_audio(audit_id: int):
    path = settings.audio_dir / f"{audit_id}.wav"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio not found")
    return FileResponse(path, media_type="audio/wav", filename=f"tim-{audit_id}.wav")


@router.get("/api/voice/host")
def api_host_state():
    return host_status()


@router.post("/api/voice/host")
def api_host(body: HostIn):
    if not body.enabled:
        return stop_host_listener()
    if body.device_id is None:
        raise HTTPException(status_code=400, detail="device_id is required to start the host listener")
    _device_or_404(body.device_id)
    return start_host_listener(body.device_id)
