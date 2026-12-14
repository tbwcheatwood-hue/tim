"""Telemetry and Interface Module (T.I.M.) — application entrypoint."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app import db
from app.config import settings
from app.services import runtime
from app.services.diagnostic_service import scene_for_dtcs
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
from app.services.features import probe
from app.services.garage_bus import bus
from app.services.manual_service import ingest_pdf, manual_path
from app.services.orchestrator import take_snapshot
from app.services.query_service import search
from app.services.spec_service import specs_for_mesh
from app.services.vehicle import resolve_hotspot

templates = Jinja2Templates(directory=str(settings.template_dir))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    runtime.set_loop(asyncio.get_running_loop())
    yield
    manager.reset()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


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


class HotspotIn(BaseModel):
    model_id: str | None = None
    display_name: str | None = None
    subsystem: str | None = None
    spec_query: str | None = None
    manual_page: int | None = None
    part_number: str | None = None
    service_interval: str | None = None
    dtc_codes: list[str] = Field(default_factory=list)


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


class SettingsIn(BaseModel):
    whisper_model: str | None = None
    tts_engine: str | None = None
    llm_base_url: str | None = None
    ollama_url: str | None = None
    obd_port: str | None = None
    obd_baud: str | None = None
    obd_host: str | None = None
    obd_tcp_port: str | None = None


class HostIn(BaseModel):
    enabled: bool
    device_id: int | None = None


def _device_or_404(device_id: int) -> dict:
    device = db.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


def _part_payload(device_id: int, mesh_name: str, model_id: str) -> dict:
    hotspot, resolved_from = resolve_hotspot(device_id, model_id, mesh_name)
    spec_query = (hotspot or {}).get("spec_query")
    specs = specs_for_mesh(device_id, mesh_name, spec_query)
    chunks = search(device_id, spec_query or mesh_name.replace("_", " "), limit=3)
    maintenance = db.list_maintenance(device_id, (hotspot or {}).get("mesh_name"))
    definitions = [get_dtc(code) for code in (hotspot or {}).get("dtc_codes") or []]
    return {
        "mesh_name": mesh_name,
        "model_id": model_id,
        "hotspot": hotspot,
        "resolved_from": resolved_from,
        "specs": specs,
        "chunks": chunks,
        "maintenance": maintenance,
        "dtc_definitions": definitions,
    }


@app.get("/")
def home(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {"devices": db.list_devices(), "app_name": settings.app_name, "app_short": settings.app_short},
    )


@app.get("/devices/{device_id}")
def device_page(request: Request, device_id: int, hud: int = 0):
    device = _device_or_404(device_id)
    return templates.TemplateResponse(
        request,
        "device.html",
        {
            "device": device,
            "vehicle": db.get_vehicle(device_id),
            "manuals": db.list_manuals(device_id),
            "specs": db.list_specs(device_id),
            "app_name": settings.app_name,
            "app_short": settings.app_short,
            "hud": bool(hud),
            "scenarios": SCENARIOS,
        },
    )


@app.get("/viewer/{device_id}")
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


@app.get("/settings")
def settings_page(request: Request):
    return templates.TemplateResponse(
        request,
        "settings.html",
        {"app_name": settings.app_name, "settings": db.all_settings(), "features": probe()},
    )


@app.get("/api/health")
def health():
    return {"ok": True, "name": settings.app_name, "short": settings.app_short}


@app.get("/api/features")
def features():
    return probe()


@app.get("/api/settings")
def get_settings():
    return db.all_settings()


@app.put("/api/settings")
def put_settings(body: SettingsIn):
    allowed = {"tiny.en", "base.en", "small.en"}
    for key, value in body.model_dump(exclude_none=True).items():
        if key == "whisper_model" and value not in allowed:
            raise HTTPException(status_code=400, detail="Whisper model must be tiny.en, base.en, or small.en")
        if key == "tts_engine" and value not in {"auto", "piper", "kokoro", "espeak", "synth"}:
            raise HTTPException(status_code=400, detail="Unknown TTS engine")
        db.set_setting(key, str(value))
    return db.all_settings()


@app.get("/api/dtc")
def all_dtc():
    return list_dtcs()


@app.get("/api/dtc/{code}")
def one_dtc(code: str):
    info = get_dtc(code)
    info["scene_command"] = scene_for_dtcs([info["code"]], {})
    return info


@app.get("/api/telemetry/scenarios")
def scenarios():
    return [{"id": key, "summary": value} for key, value in SCENARIOS.items()]


@app.post("/api/demo/seed")
def demo_seed():
    from scripts.seed_demo import seed_demo

    return seed_demo()


@app.get("/api/devices")
def api_devices():
    return db.list_devices()


@app.post("/api/devices")
def api_create_device(body: DeviceIn):
    return db.create_device(**body.model_dump())


@app.get("/api/devices/{device_id}")
def api_device(device_id: int):
    device = _device_or_404(device_id)
    return {
        "device": device,
        "vehicle": db.get_vehicle(device_id),
        "manuals": db.list_manuals(device_id),
        "specs": db.list_specs(device_id),
        "hotspots": db.list_hotspots(device_id),
        "telemetry": manager.get(device_id).state() if manager.get(device_id) else {"running": False, "scenarios": SCENARIOS},
    }


@app.patch("/api/devices/{device_id}")
def api_patch_device(device_id: int, body: DevicePatch):
    _device_or_404(device_id)
    return db.update_device(device_id, body.model_dump(exclude_none=True))


@app.delete("/api/devices/{device_id}")
def api_delete_device(device_id: int):
    _device_or_404(device_id)
    db.delete_device(device_id)
    return {"ok": True}


@app.get("/api/devices/{device_id}/vehicle")
def api_vehicle(device_id: int):
    _device_or_404(device_id)
    return db.get_vehicle(device_id) or {}


@app.put("/api/devices/{device_id}/vehicle")
def api_put_vehicle(device_id: int, body: VehicleIn):
    _device_or_404(device_id)
    return db.upsert_vehicle(device_id, body.model_dump())


@app.get("/api/devices/{device_id}/manuals")
def api_manuals(device_id: int):
    _device_or_404(device_id)
    return db.list_manuals(device_id)


@app.post("/api/devices/{device_id}/manuals")
async def api_upload_manual(device_id: int, file: UploadFile = File(...)):
    _device_or_404(device_id)
    data = await file.read()
    try:
        return ingest_pdf(device_id, file.filename or "manual.pdf", data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/manuals/{manual_id}/file")
def api_manual_file(manual_id: int):
    manual = db.get_manual(manual_id)
    if not manual:
        raise HTTPException(status_code=404, detail="Manual not found")
    path = manual_path(manual)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Manual file is missing")
    return FileResponse(path, media_type="application/pdf", filename=manual["filename"])


@app.get("/api/devices/{device_id}/specs")
def api_specs(device_id: int):
    _device_or_404(device_id)
    return db.list_specs(device_id)


@app.post("/api/devices/{device_id}/specs/extract")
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


@app.post("/api/specs/{spec_id}/verify")
def api_verify_spec(spec_id: int, verified: bool = True):
    spec = db.verify_spec(spec_id, verified)
    if not spec:
        raise HTTPException(status_code=404, detail="Spec not found")
    return spec


@app.post("/api/devices/{device_id}/query")
def api_query(device_id: int, body: QueryIn):
    _device_or_404(device_id)
    return {"results": search(device_id, body.question, limit=6)}


@app.post("/api/devices/{device_id}/maintenance")
def api_maintenance(device_id: int, body: MaintenanceIn):
    _device_or_404(device_id)
    return db.add_maintenance(device_id, body.note, body.mesh_name)


@app.get("/api/devices/{device_id}/parts")
def api_parts(device_id: int, model_id: str | None = None):
    _device_or_404(device_id)
    return db.list_hotspots(device_id, model_id)


@app.get("/api/devices/{device_id}/parts/{mesh_name}")
def api_part(device_id: int, mesh_name: str, model_id: str | None = None):
    device = _device_or_404(device_id)
    model = model_id or device["model3d_id"]
    return _part_payload(device_id, mesh_name, model)


@app.put("/api/devices/{device_id}/parts/{mesh_name}")
def api_put_part(device_id: int, mesh_name: str, body: HotspotIn):
    device = _device_or_404(device_id)
    model = body.model_id or device["model3d_id"]
    saved = db.upsert_hotspot(device_id, model, mesh_name, body.model_dump())
    return _part_payload(device_id, mesh_name, model) | {"hotspot": saved}


@app.delete("/api/devices/{device_id}/parts/{mesh_name}")
def api_delete_part(device_id: int, mesh_name: str, model_id: str | None = None):
    device = _device_or_404(device_id)
    model = model_id or device["model3d_id"]
    db.delete_hotspot(device_id, model, mesh_name)
    return {"ok": True}


@app.post("/api/devices/{device_id}/models3d")
async def api_upload_model(device_id: int, file: UploadFile = File(...)):
    _device_or_404(device_id)
    name = Path(file.filename or "model.glb").name
    if not name.lower().endswith((".glb", ".gltf")):
        raise HTTPException(status_code=400, detail="Upload a .glb or .gltf assembly")
    folder = settings.model_dir / str(device_id)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    target.write_bytes(await file.read())
    db.update_device(device_id, {"custom_model": name, "model3d_id": "custom"})
    return {"model_id": "custom", "filename": name, "url": f"/api/devices/{device_id}/models3d/{name}"}


@app.get("/api/devices/{device_id}/models3d/{filename}")
def api_model_file(device_id: int, filename: str):
    _device_or_404(device_id)
    safe = Path(filename).name
    path = settings.model_dir / str(device_id) / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="Model not found")
    media = "model/gltf+json" if safe.endswith(".gltf") else "model/gltf-binary"
    return FileResponse(path, media_type=media, filename=safe)


@app.post("/api/devices/{device_id}/telemetry/start")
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


@app.post("/api/devices/{device_id}/telemetry/stop")
async def api_telemetry_stop(device_id: int):
    _device_or_404(device_id)
    await manager.stop(device_id)
    return {"running": False}


@app.get("/api/devices/{device_id}/telemetry/state")
def api_telemetry_state(device_id: int):
    _device_or_404(device_id)
    session = manager.get(device_id)
    if session is None:
        return {"running": False, "scenarios": SCENARIOS, "latest": None}
    return session.state()


@app.post("/api/devices/{device_id}/telemetry/scenario")
async def api_scenario(device_id: int, body: ScenarioIn):
    _device_or_404(device_id)
    if body.scenario not in SCENARIOS:
        raise HTTPException(status_code=400, detail="Unknown simulator scenario")
    try:
        session = await manager.set_scenario(device_id, body.scenario)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return session.state()


@app.post("/api/devices/{device_id}/telemetry/clear")
async def api_clear(device_id: int):
    _device_or_404(device_id)
    try:
        session = await manager.clear_faults(device_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return session.state()


@app.post("/api/devices/{device_id}/telemetry/snapshot")
async def api_snapshot(device_id: int, trigger: str = "manual"):
    _device_or_404(device_id)
    return await take_snapshot(device_id, trigger)


@app.get("/api/devices/{device_id}/telemetry/snapshots")
def api_snapshots(device_id: int):
    _device_or_404(device_id)
    return db.list_snapshots(device_id)


@app.get("/api/devices/{device_id}/telemetry/sessions")
def api_sessions(device_id: int):
    _device_or_404(device_id)
    return db.list_sessions(device_id)


@app.post("/api/devices/{device_id}/voice/transcribe")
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


@app.post("/api/devices/{device_id}/voice/command")
async def api_voice_command(device_id: int, body: VoiceText):
    _device_or_404(device_id)
    return await handle_command(device_id, body.text, play_local=body.play_local)


@app.get("/api/devices/{device_id}/voice/log")
def api_voice_log(device_id: int):
    _device_or_404(device_id)
    return db.list_voice_log(device_id)


@app.get("/api/voice/audio/{audit_id}")
def api_voice_audio(audit_id: int):
    path = settings.audio_dir / f"{audit_id}.wav"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio not found")
    return FileResponse(path, media_type="audio/wav", filename=f"tim-{audit_id}.wav")


@app.get("/api/voice/host")
def api_host_state():
    return host_status()


@app.post("/api/voice/host")
def api_host(body: HostIn):
    if not body.enabled:
        return stop_host_listener()
    if body.device_id is None:
        raise HTTPException(status_code=400, detail="device_id is required to start the host listener")
    _device_or_404(body.device_id)
    return start_host_listener(body.device_id)


async def _handle_ws_message(device_id: int, payload: dict) -> None:
    kind = payload.get("type")
    if kind == "ping":
        await bus.publish(device_id, {"type": "pong", "device_id": device_id})
    elif kind == "voice_state":
        state = payload.get("state", "idle")
        if state in {"idle", "listening", "transcribing", "thinking", "speaking"}:
            await bus.publish(device_id, {"type": "voice_state", "state": state, "device_id": device_id})


@app.websocket("/ws/garage/{device_id}")
async def ws_garage(websocket: WebSocket, device_id: int):
    await websocket.accept()
    slot = bus.register(device_id)

    async def pump() -> None:
        while True:
            message = await slot.queue.get()
            await websocket.send_json(message)

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            payload = await websocket.receive_json()
            if isinstance(payload, dict):
                await _handle_ws_message(device_id, payload)
    except WebSocketDisconnect:
        pass
    finally:
        pump_task.cancel()
        try:
            await pump_task
        except (asyncio.CancelledError, Exception):
            pass
        bus.unregister(device_id, slot)


@app.get("/sw.js")
def service_worker():
    path = settings.static_dir / "sw.js"
    return FileResponse(path, media_type="application/javascript")


app.mount("/static", StaticFiles(directory=str(settings.static_dir)), name="static")
