"""Telemetry and Interface Module (T.I.M.) — application entrypoint."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path

import httpx

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app import db
from app.config import settings
from app.services import ai_manager, llm_client, runtime
from app.services.diagnostic_service import (
    advance_tree,
    anomaly_prompt_block,
    current_tree,
    evaluate_anomalies,
    scene_for_dtcs,
    start_tree,
    stop_tree,
)
from app.services.diagnose_service import diagnostics_payload
from app.services.providers import AdapterBusy, ProviderUnavailable, ReadOnlyViolation
from app.services.dtc_dictionary import get_dtc, list_dtcs
from app.services.extensions.obd import (
    manager,
    recording_status,
    replay_control,
    replay_session,
    replay_status,
    start_recording,
    stop_recording,
)
from app.services.extensions.voice import (
    handle_command,
    host_status,
    start_host_listener,
    stop_host_listener,
    transcribe_bytes,
)
from app.services import capture_import, module_scan as module_scan_service, observed_map
from app.services.features import probe
from app.services.providers import registry as provider_registry
from app.services import fuel_map as fuel_map_service
from app.services.garage_bus import bus
from app.services.manual_service import ingest_pdf, manual_path, reindex_device, reindex_manual
from app.services.obd_catalog import catalog_payload
from app.services.orchestrator import answer_with_tools, take_snapshot
from app.services.query_service import (
    list_pins,
    pin_page,
    pinned_search,
    search,
    search_manual,
    unpin_page,
)
from app.services.spec_service import lookup_spec, specs_for_mesh
from app.services.vehicle import (
    compute_due_intervals,
    delete_vehicle_model,
    maintenance_entry_payload,
    resolve_hotspot,
    safe_model_name,
    save_maintenance_photo,
    save_vehicle_model,
    upsert_interval_for_mesh,
    vehicle_model_path,
    vehicle_model_payload,
)

templates = Jinja2Templates(directory=str(settings.template_dir))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    runtime.set_loop(asyncio.get_running_loop())
    yield
    manager.reset()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


class DeviceIn(BaseModel):
    name: str = ""
    kind: str = "vehicle"
    nickname: str | None = None
    fuel_type: str | None = None
    year: int | None = None
    make: str | None = None
    model: str | None = None
    engine_code: str | None = None
    notes: str = ""
    model3d_id: str | None = None


class DevicePatch(BaseModel):
    name: str | None = None
    kind: str | None = None
    nickname: str | None = None
    fuel_type: str | None = None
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
    question: str = Field(max_length=2000)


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
    mode: str = "auto"
    # Fixture selector only: no screen sends it, and the session layer refuses a
    # simulator session unless the test gate is on.
    scenario: str = "healthy_idle"
    port: str | None = None
    host: str | None = None
    tcp_port: int = 35000
    baud: int = 38400


class VoiceText(BaseModel):
    text: str = Field(max_length=2000)
    play_local: bool = False


class SettingsIn(BaseModel):
    whisper_model: str | None = None
    tts_engine: str | None = None
    llm_base_url: str | None = None
    ollama_url: str | None = None
    llm_endpoints: str | None = None
    obd_port: str | None = None
    obd_baud: str | None = None
    obd_host: str | None = None
    obd_tcp_port: str | None = None
    voice_mode: str | None = None
    wake_phrase: str | None = None
    vad_floor_dbfs: str | None = None
    vad_hangover_ms: str | None = None


class HostIn(BaseModel):
    enabled: bool
    device_id: int | None = None


def _device_or_404(device_id: int) -> dict:
    device = db.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


async def _device_or_404_async(device_id: int) -> dict:
    """The same lookup for ``async def`` routes, off the event loop."""
    device = await run_in_threadpool(db.get_device, device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


async def _read_upload(file: UploadFile, limit: int, label: str) -> bytes:
    """Reads an upload one megabyte at a time and enforces its size ceiling."""
    blocks: list[bytes] = []
    size = 0
    while True:
        block = await file.read(1024 * 1024)
        if not block:
            break
        size += len(block)
        if size > limit:
            raise HTTPException(status_code=413, detail=f"That {label} is larger than the upload limit")
        blocks.append(block)
    data = b"".join(blocks)
    if not data:
        raise HTTPException(status_code=400, detail=f"The {label} was empty")
    return data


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
        },
    )


@app.get("/viewer/{device_id}")
def viewer_page(
    request: Request,
    device_id: int,
    page: int = 1,
    manual_id: int | None = None,
    manual: int | None = None,
    q: str = "",
    highlight: str = "",
):
    """Docked manual viewer. ``manual`` and ``q`` are the aliases the BM25
    deep links use, ``manual_id`` and ``highlight`` stay for older links."""
    device = _device_or_404(device_id)
    manuals = db.list_manuals(device_id)
    chosen = manual or manual_id
    return templates.TemplateResponse(
        request,
        "viewer.html",
        {
            "device": device,
            "manuals": manuals,
            "page": page,
            "manual_id": chosen or (manuals[0]["id"] if manuals else None),
            "highlight": highlight or q,
            "query": q,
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
        if key == "voice_mode" and value not in {"push_to_talk", "hands_free_wake"}:
            raise HTTPException(status_code=400, detail="voice_mode must be push_to_talk or hands_free_wake")
        if key == "vad_floor_dbfs":
            try:
                float(value)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="vad_floor_dbfs must be a number") from exc
        if key == "vad_hangover_ms":
            try:
                int(value)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="vad_hangover_ms must be an integer") from exc
        if key == "llm_endpoints" and str(value).strip():
            import json as _json

            try:
                parsed = _json.loads(value)
            except _json.JSONDecodeError as exc:
                raise HTTPException(status_code=400, detail="llm_endpoints must be a JSON array") from exc
            if not isinstance(parsed, list):
                raise HTTPException(status_code=400, detail="llm_endpoints must be a JSON array")
            for item in parsed:
                if not isinstance(item, dict) or not (item.get("base_url") or "").strip():
                    raise HTTPException(status_code=400, detail="Each endpoint needs a base_url")
                kind = item.get("kind") or "openai"
                if kind not in {"openai", "ollama"}:
                    raise HTTPException(status_code=400, detail="Endpoint kind must be openai or ollama")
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


@app.get("/api/devices")
def api_devices():
    return db.list_devices()


@app.post("/api/devices")
def api_create_device(body: DeviceIn):
    payload = body.model_dump()
    nickname = (payload.get("nickname") or "").strip() or None
    identity = " ".join(
        str(part).strip() for part in (payload.get("year"), payload.get("make"), payload.get("model")) if part
    )
    name = (payload.get("name") or "").strip() or identity or nickname or ""
    if not name:
        raise HTTPException(status_code=400, detail="Give the vehicle a nickname or a year, make and model")
    payload.update({"name": name, "nickname": nickname})
    fuel = (payload.get("fuel_type") or "").strip().lower() or None
    payload["fuel_type"] = fuel
    return db.create_device(**payload)


@app.get("/api/devices/{device_id}")
def api_device(device_id: int):
    device = _device_or_404(device_id)
    return {
        "device": device,
        "vehicle": db.get_vehicle(device_id),
        "manuals": db.list_manuals(device_id),
        "specs": db.list_specs(device_id),
        "hotspots": db.list_hotspots(device_id),
        "model3d": vehicle_model_payload(device_id),
        "vehicle_match": _vehicle_match(device_id),
        "telemetry": manager.get(device_id).state() if manager.get(device_id) else {"running": False},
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
    await _device_or_404_async(device_id)
    data = await _read_upload(file, settings.max_pdf_bytes, "PDF")
    try:
        # PDF parsing is blocking work: keep it off the event loop.
        return await run_in_threadpool(ingest_pdf, device_id, file.filename or "manual.pdf", data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/manuals/{manual_id}/file")
def api_manual_file(manual_id: int):
    manual = db.get_manual(manual_id)
    if not manual:
        raise HTTPException(status_code=404, detail="Manual not found")
    try:
        path = manual_path(manual)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not path.is_file():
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
        try:
            path = manual_path(manual)
        except ValueError:
            continue
        if not path.is_file():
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
    await _device_or_404_async(device_id)
    name = Path(file.filename or "model.glb").name
    if not name or not name.lower().endswith((".glb", ".gltf")):
        raise HTTPException(status_code=400, detail="Upload a .glb or .gltf assembly")
    data = await _read_upload(file, settings.max_model_bytes, "3D model")
    folder = settings.model_dir / str(device_id)
    await run_in_threadpool(folder.mkdir, parents=True, exist_ok=True)
    target = folder / name
    await run_in_threadpool(target.write_bytes, data)
    await run_in_threadpool(db.update_device, device_id, {"custom_model": name, "model3d_id": "custom"})
    return {"model_id": "custom", "filename": name, "url": f"/api/devices/{device_id}/models3d/{name}"}


@app.get("/api/devices/{device_id}/models3d/{filename}")
def api_model_file(device_id: int, filename: str):
    _device_or_404(device_id)
    safe = Path(filename).name
    folder = (settings.model_dir / str(device_id)).resolve()
    path = (folder / safe).resolve()
    if path.parent != folder or not path.is_file():
        raise HTTPException(status_code=404, detail="Model not found")
    media = "model/gltf+json" if safe.endswith(".gltf") else "model/gltf-binary"
    return FileResponse(path, media_type=media, filename=safe)


@app.post("/api/vehicles/{vehicle_id}/model3d")
async def api_vehicle_model_upload(vehicle_id: int, file: UploadFile = File(...)):
    """Stores one CAD assembly for a vehicle and points the lab at it."""
    await _device_or_404_async(vehicle_id)
    try:
        name = safe_model_name(file.filename or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    data = await _read_upload(file, settings.max_model_bytes, "3D model")
    try:
        saved = await run_in_threadpool(save_vehicle_model, vehicle_id, name, data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "model_id": "custom",
        "filename": saved["filename"],
        "bytes": saved["bytes"],
        "sha256": saved["sha256"],
        "url": f"/api/vehicles/{vehicle_id}/model3d",
        "meta": {
            "filename": saved["filename"],
            "bytes": saved["bytes"],
            "sha256": saved["sha256"],
            "media_type": saved["media_type"],
            "uploaded_at": saved["uploaded_at"],
        },
    }


@app.get("/api/vehicles/{vehicle_id}/model3d")
def api_vehicle_model_file(vehicle_id: int, request: Request):
    """Serves the stored assembly with an ETag so a reload costs a 304."""
    _device_or_404(vehicle_id)
    stored = db.get_vehicle_model(vehicle_id)
    if not stored:
        raise HTTPException(status_code=404, detail="This vehicle has no custom assembly")
    try:
        path = vehicle_model_path(vehicle_id, str(stored.get("path") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The stored assembly file is missing")
    meta = stored.get("meta") or {}
    digest = str(meta.get("sha256") or "")
    etag = f'"{digest}"' if digest else ""
    headers = {"Cache-Control": "no-cache"}
    if etag:
        headers["ETag"] = etag
        sent = {tag.strip() for tag in (request.headers.get("if-none-match") or "").split(",") if tag.strip()}
        if etag in sent or f"W/{etag}" in sent:
            return Response(status_code=304, headers=headers)
    media = str(meta.get("media_type") or "")
    if media not in {"model/gltf-binary", "model/gltf+json"}:
        media = "model/gltf+json" if path.suffix.lower() == ".gltf" else "model/gltf-binary"
    return FileResponse(
        path,
        media_type=media,
        headers=headers,
        filename=str(meta.get("filename") or path.name),
    )


@app.delete("/api/vehicles/{vehicle_id}/model3d")
def api_vehicle_model_delete(vehicle_id: int):
    """Reverts the vehicle to the built-in procedural assembly."""
    _device_or_404(vehicle_id)
    delete_vehicle_model(vehicle_id)
    return {"ok": True, "model_id": "inline4_engine"}


@app.post("/api/devices/{device_id}/telemetry/start")
async def api_telemetry_start(device_id: int, body: TelemetryStart):
    await _device_or_404_async(device_id)
    # "simulator" stays a test fixture: the session layer refuses it unless the
    # test gate is set, so a normal install only ever opens a real adapter.
    if body.mode not in {"simulator", "serial", "rfcomm", "tcp", "auto"}:
        raise HTTPException(status_code=400, detail="Unknown telemetry mode")
    try:
        session = await manager.start(
            device_id,
            mode=body.mode,
            scenario=body.scenario,
            port=body.port,
            host=body.host,
            tcp_port=body.tcp_port,
            baud=body.baud,
        )
    except (RuntimeError, OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc) or "The adapter did not open") from exc
    return session.state()


@app.post("/api/devices/{device_id}/telemetry/stop")
async def api_telemetry_stop(device_id: int):
    await _device_or_404_async(device_id)
    try:
        await manager.stop(device_id)
    except (RuntimeError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc) or "The adapter did not close") from exc
    return {"running": False}


@app.get("/api/devices/{device_id}/telemetry/state")
def api_telemetry_state(device_id: int):
    _device_or_404(device_id)
    session = manager.get(device_id)
    if session is None:
        return {
            "running": False,
            "latest": None,
            "recording": recording_status(device_id),
            "replay": replay_status(device_id),
        }
    state = session.state()
    state["recording"] = recording_status(device_id)
    state["replay"] = replay_status(device_id)
    return state


@app.post("/api/devices/{device_id}/telemetry/snapshot")
async def api_snapshot(device_id: int, trigger: str = "manual"):
    await _device_or_404_async(device_id)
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
    await _device_or_404_async(device_id)
    await bus.publish(device_id, {"type": "voice_state", "state": "transcribing", "device_id": device_id})
    data = await _read_upload(file, settings.max_audio_bytes, "recording")
    suffix = Path(file.filename or "audio.webm").suffix or ".webm"
    # Whisper runs on the CPU: never call it on the event loop thread.
    heard = await run_in_threadpool(transcribe_bytes, data, suffix)
    command = None
    if heard.get("transcript"):
        command = await handle_command(device_id, heard["transcript"], play_local=play_local)
    else:
        await bus.publish(device_id, {"type": "voice_state", "state": "idle", "device_id": device_id})
    return {**heard, "command": command}


@app.post("/api/devices/{device_id}/voice/command")
async def api_voice_command(device_id: int, body: VoiceText):
    await _device_or_404_async(device_id)
    if not body.text.strip():
        raise HTTPException(status_code=400, detail="Say or type a command first")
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


# ------------------------------------------------- telemetry recording API ----


class RecordIn(BaseModel):
    notes: str = ""


class ReplayIn(BaseModel):
    session_id: int
    speed_multiplier: float = 1.0


class ReplayControlIn(BaseModel):
    action: str
    position: float | None = None


class TreeIn(BaseModel):
    code: str


class TreeActionIn(BaseModel):
    action: str


class LedgerIn(BaseModel):
    work_performed: str = ""
    note: str = ""
    mesh_name: str | None = None
    service_date: str | None = None
    mileage: int | None = None
    category: str = ""
    parts: list[str] = Field(default_factory=list)
    cost: float | None = None
    notes: str = ""
    photo_path: str | None = None


class LedgerPatch(BaseModel):
    work_performed: str | None = None
    note: str | None = None
    mesh_name: str | None = None
    service_date: str | None = None
    mileage: int | None = None
    category: str | None = None
    parts: list[str] | None = None
    cost: float | None = None
    notes: str | None = None
    photo_path: str | None = None


class SpecSheetIn(BaseModel):
    category: str = "other"
    spec_key: str
    spec_value: str
    unit: str = ""
    manual_page: int | None = None
    manual_id: int | None = None
    part_3d_id: str | None = None


class IntervalIn(BaseModel):
    task_name: str
    interval_miles: int | None = None
    interval_days: int | None = None
    last_mileage: int | None = None
    last_date: str | None = None
    manual_page: int | None = None
    part_3d_id: str | None = None
    mesh_name: str | None = None


class IntervalPatch(BaseModel):
    task_name: str | None = None
    interval_miles: int | None = None
    interval_days: int | None = None
    last_mileage: int | None = None
    last_date: str | None = None
    manual_page: int | None = None
    part_3d_id: str | None = None


class PinIn(BaseModel):
    manual_id: int
    page_num: int
    label: str = ""


@app.post("/api/devices/{device_id}/telemetry/record/start")
def api_record_start(device_id: int, body: RecordIn | None = None):
    device = _device_or_404(device_id)
    match = _vehicle_match(device_id)
    if match["state"] == "mismatch":
        raise HTTPException(
            status_code=409,
            detail=(
                "The connected vehicle does not match this profile. "
                f"{match['reason']} Start a session on the right profile first."
            ),
        )
    notes = (body.notes if body else "") or f"Recording for {device['name']}"
    return start_recording(device_id, notes)


@app.post("/api/devices/{device_id}/telemetry/record/stop")
def api_record_stop(device_id: int):
    _device_or_404(device_id)
    return stop_recording()


@app.get("/api/devices/{device_id}/telemetry/record/status")
def api_record_status(device_id: int):
    _device_or_404(device_id)
    return recording_status(device_id)


@app.get("/api/devices/{device_id}/telemetry/recordings")
def api_recordings(device_id: int):
    _device_or_404(device_id)
    return {"recordings": db.list_recordings(device_id)}


@app.delete("/api/devices/{device_id}/telemetry/recordings/{session_id}")
def api_recording_delete(device_id: int, session_id: int):
    _device_or_404(device_id)
    row = db.get_session(session_id)
    if row is None or int(row["device_id"]) != int(device_id):
        raise HTTPException(status_code=404, detail="recording not found")
    if str(row.get("source_mode") or "") == "capture":
        raise HTTPException(status_code=400, detail="that session is a capture replay, not a recording")
    if int(recording_status(device_id).get("session_id") or 0) == int(session_id):
        # The recorder would keep writing into a row that no longer exists.
        raise HTTPException(status_code=409, detail="that recording is still running, stop it first")
    db.delete_session(session_id)
    return {"ok": True, "deleted": {"id": session_id, "device_id": device_id}}


@app.get("/api/devices/{device_id}/telemetry/events")
def api_telemetry_events(device_id: int, limit: int = 100):
    _device_or_404(device_id)
    return {"events": db.list_dtc_events(device_id, max(1, min(limit, 500)))}


@app.post("/api/devices/{device_id}/telemetry/replay")
async def api_replay(device_id: int, body: ReplayIn):
    await _device_or_404_async(device_id)
    try:
        return await replay_session(device_id, body.session_id, body.speed_multiplier)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/devices/{device_id}/telemetry/replay")
def api_replay_status(device_id: int):
    _device_or_404(device_id)
    return replay_status(device_id)


@app.post("/api/devices/{device_id}/telemetry/replay/control")
async def api_replay_control(device_id: int, body: ReplayControlIn):
    await _device_or_404_async(device_id)
    if body.action not in {"pause", "resume", "stop", "seek"}:
        raise HTTPException(status_code=400, detail="action must be pause, resume, stop, or seek")
    return await replay_control(device_id, body.action, body.position)


@app.get("/api/devices/{device_id}/telemetry/anomalies")
def api_anomalies(device_id: int):
    _device_or_404(device_id)
    session = manager.get(device_id)
    samples = session.ring.snapshot()[-20:] if session else []
    return {
        "anomalies": evaluate_anomalies(samples),
        "window": len(samples),
        "block": anomaly_prompt_block(samples),
    }


# -------------------------------------------------- guided diagnostic trees ----


@app.post("/api/devices/{device_id}/diagnostic/tree")
def api_tree_start(device_id: int, body: TreeIn):
    _device_or_404(device_id)
    try:
        return start_tree(device_id, body.code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/devices/{device_id}/diagnostic/tree")
def api_tree_get(device_id: int):
    _device_or_404(device_id)
    payload = current_tree(device_id)
    if payload is None:
        return {"active": False, "device_id": device_id}
    return payload


@app.post("/api/devices/{device_id}/diagnostic/tree/advance")
def api_tree_advance(device_id: int, body: TreeActionIn):
    _device_or_404(device_id)
    try:
        return advance_tree(device_id, body.action)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/devices/{device_id}/diagnostic/tree")
def api_tree_stop(device_id: int):
    _device_or_404(device_id)
    try:
        return stop_tree(device_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ------------------------------------------------------- manual search/pins ----


@app.get("/api/devices/{device_id}/search")
def api_search_manual(device_id: int, q: str = "", limit: int = 10):
    _device_or_404(device_id)
    return {"results": search_manual(device_id, q, max(1, min(limit, 50)))}


@app.get("/api/devices/{device_id}/pins")
def api_pins(device_id: int):
    _device_or_404(device_id)
    return {"pins": list_pins(device_id)}


@app.post("/api/devices/{device_id}/pins")
def api_pin(device_id: int, body: PinIn):
    _device_or_404(device_id)
    if not db.get_manual(body.manual_id):
        raise HTTPException(status_code=404, detail="Manual not found")
    return pin_page(device_id, body.manual_id, body.page_num, body.label)


@app.delete("/api/manual-pins/{pin_id}")
def api_unpin(pin_id: int):
    return unpin_page(pin_id)


@app.get("/api/devices/{device_id}/pins/search")
def api_pinned_search(device_id: int, q: str = "", limit: int = 10):
    _device_or_404(device_id)
    return {"results": pinned_search(device_id, q, max(1, min(limit, 50)))}


@app.post("/api/devices/{device_id}/manuals/reindex")
def api_reindex_device(device_id: int):
    _device_or_404(device_id)
    return reindex_device(device_id)


@app.post("/api/manuals/{manual_id}/reindex")
def api_reindex_manual(manual_id: int):
    if not db.get_manual(manual_id):
        raise HTTPException(status_code=404, detail="Manual not found")
    try:
        return reindex_manual(manual_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# ---------------------------------------------------- maintenance ledger ----


@app.get("/api/devices/{device_id}/maintenance")
def api_maintenance_list(device_id: int):
    _device_or_404(device_id)
    return maintenance_entry_payload(device_id)


@app.post("/api/devices/{device_id}/maintenance/entries")
def api_maintenance_create(device_id: int, body: LedgerIn):
    _device_or_404(device_id)
    fields = body.model_dump()
    if not (fields.get("work_performed") or fields.get("note")):
        raise HTTPException(status_code=400, detail="Describe the work performed")
    fields["parts_json"] = fields.pop("parts", [])
    entry = db.add_maintenance_entry(device_id, fields)
    return {"entry": entry, "ledger": maintenance_entry_payload(device_id)}


@app.patch("/api/maintenance/{entry_id}")
def api_maintenance_update(entry_id: int, body: LedgerPatch):
    if db.get_maintenance_entry(entry_id) is None:
        raise HTTPException(status_code=404, detail="Maintenance entry not found")
    fields = body.model_dump(exclude_none=True)
    if body.parts is not None:
        fields["parts_json"] = body.parts
        fields.pop("parts", None)
    return db.update_maintenance_entry(entry_id, fields)


@app.delete("/api/maintenance/{entry_id}")
def api_maintenance_delete(entry_id: int):
    if db.get_maintenance_entry(entry_id) is None:
        raise HTTPException(status_code=404, detail="Maintenance entry not found")
    db.delete_maintenance_entry(entry_id)
    return {"ok": True}


@app.post("/api/devices/{device_id}/maintenance/{entry_id}/photo")
async def api_maintenance_photo(device_id: int, entry_id: int, file: UploadFile = File(...)):
    """Stores a phone photo against one ledger entry (under-the-hood capture)."""
    await _device_or_404_async(device_id)
    entry = await run_in_threadpool(db.get_maintenance_entry, entry_id)
    if entry is None or int(entry["device_id"]) != int(device_id):
        raise HTTPException(status_code=404, detail="Maintenance entry not found")
    data = await _read_upload(file, settings.max_photo_bytes, "photo")
    try:
        path = await run_in_threadpool(save_maintenance_photo, device_id, file.filename or "photo.jpg", data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await run_in_threadpool(db.update_maintenance_entry, entry_id, {"photo_path": path})


PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif"}


@app.get("/api/devices/{device_id}/photos/{filename}")
def api_photo(device_id: int, filename: str):
    _device_or_404(device_id)
    safe = Path(filename).name
    if Path(safe).suffix.lower() not in PHOTO_SUFFIXES:
        raise HTTPException(status_code=404, detail="Photo not found")
    folder = (settings.data_dir / "photos" / str(device_id)).resolve()
    path = (folder / safe).resolve()
    if path.parent != folder or not path.is_file():
        raise HTTPException(status_code=404, detail="Photo not found")
    return FileResponse(path)


# ------------------------------------------------------------ spec sheet ----


@app.get("/api/devices/{device_id}/spec-sheet")
def api_spec_sheet(device_id: int, category: str | None = None, q: str = ""):
    _device_or_404(device_id)
    return {"specs": db.list_vehicle_specs(device_id, category or None, q)}


@app.post("/api/devices/{device_id}/spec-sheet")
def api_spec_sheet_add(device_id: int, body: SpecSheetIn):
    _device_or_404(device_id)
    if not body.spec_key.strip() or not body.spec_value.strip():
        raise HTTPException(status_code=400, detail="spec_key and spec_value are required")
    return db.upsert_vehicle_spec(
        device_id, body.category or "other", body.spec_key.strip(), body.spec_value.strip(),
        body.unit, body.manual_page, body.part_3d_id, body.manual_id,
    )


@app.delete("/api/spec-sheet/{spec_id}")
def api_spec_sheet_delete(spec_id: int):
    if db.get_vehicle_spec(spec_id) is None:
        raise HTTPException(status_code=404, detail="Spec not found")
    db.delete_vehicle_spec(spec_id)
    return {"ok": True}


@app.get("/api/devices/{device_id}/spec-lookup")
def api_spec_lookup(device_id: int, q: str = "", limit: int = 5):
    _device_or_404(device_id)
    return {"specs": lookup_spec(device_id, q, max(1, min(limit, 20)))}


# ------------------------------------------------------ service intervals ----


@app.get("/api/devices/{device_id}/intervals")
def api_intervals(device_id: int, mileage: int | None = None):
    _device_or_404(device_id)
    return {"intervals": compute_due_intervals(device_id, mileage)}


@app.post("/api/devices/{device_id}/intervals")
def api_interval_add(device_id: int, body: IntervalIn):
    _device_or_404(device_id)
    if not body.task_name.strip():
        raise HTTPException(status_code=400, detail="task_name is required")
    if body.mesh_name:
        row = upsert_interval_for_mesh(
            device_id, body.mesh_name, body.task_name.strip(),
            body.interval_miles, body.interval_days, body.manual_page, body.part_3d_id,
        )
    else:
        row = db.upsert_service_interval(
            device_id, body.task_name.strip(), body.interval_miles, body.interval_days,
            body.last_mileage, body.last_date, body.manual_page, body.part_3d_id,
        )
    return {"interval": row, "intervals": compute_due_intervals(device_id)}


@app.patch("/api/intervals/{interval_id}")
def api_interval_update(interval_id: int, body: IntervalPatch):
    if db.get_service_interval(interval_id) is None:
        raise HTTPException(status_code=404, detail="Interval not found")
    return db.update_service_interval(interval_id, body.model_dump(exclude_none=True))


@app.delete("/api/intervals/{interval_id}")
def api_interval_delete(interval_id: int):
    if db.get_service_interval(interval_id) is None:
        raise HTTPException(status_code=404, detail="Interval not found")
    db.delete_service_interval(interval_id)
    return {"ok": True}


# ------------------------------------------------------------- local LLM ----


@app.get("/api/llm/endpoints")
def api_llm_endpoints():
    return {"endpoints": llm_client.endpoints(), "last_health": llm_client.last_health()}


@app.post("/api/llm/health")
def api_llm_health():
    return ai_manager.health()


@app.post("/api/devices/{device_id}/ask-tools")
async def api_ask_tools(device_id: int, body: QueryIn):
    """Streaming answer with real tool calls (PIDs, DTCs, specs, manual, 3D)."""
    await _device_or_404_async(device_id)
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question is required")
    chunks = await run_in_threadpool(search_manual, device_id, question, 4)
    context = "\n".join(f"page {hit['page_num']} ({hit['section_heading']}): {hit['snippet']}" for hit in chunks)
    return await answer_with_tools(device_id, question, context)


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
    device = db.get_device(device_id) or {}
    bus.set_state(device_id, "active_vehicle", {
        "id": device_id,
        "name": device.get("name"),
        "make": device.get("make"),
        "model": device.get("model"),
        "model3d_id": device.get("model3d_id"),
    })
    # Mirror the shared state first so a phone joining mid-session is in sync.
    await websocket.send_json(bus.snapshot_message(device_id))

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
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 -- the pump is cancelled at this point
            pass
        bus.unregister(device_id, slot)


# ------------------------------------------------- garage workspaces ----


class PidToggleIn(BaseModel):
    pinned: bool | None = None
    paused: bool | None = None
    graph_slot: int | None = None


class ConsoleIn(BaseModel):
    request: str = Field(min_length=1, max_length=24)


class VinIn(BaseModel):
    vin: str = Field(min_length=11, max_length=17)


# Read-only diagnostic requests only. No clear, no actuator test, no coding.
CONSOLE_ALLOWLIST = {
    "0100", "0101", "0104", "0105", "010C", "010D", "010E", "010F",
    "0110", "0111", "0114", "0115", "0142", "0200", "0202", "03",
    "07", "0A", "0600", "0620", "0902",
}


def _vehicle_label(device_id: int) -> dict:
    """The selected profile, for the status strip."""
    device = db.get_device(device_id) or {}
    return {
        "id": device.get("id"),
        "name": device.get("name"),
        "nickname": device.get("nickname"),
        "fuel_type": device.get("fuel_type"),
        "label": (device.get("nickname") or device.get("name") or "Vehicle"),
    }


def _vehicle_match(device_id: int) -> dict:
    """Compares the profile VIN with the VIN the adapter reports, when it does."""
    vehicle = db.get_vehicle(device_id) or {}
    profile_vin = str(vehicle.get("vin") or "").strip().upper()
    session = manager.get(device_id)
    state = session.state() if session else {}
    live_vin = str((state.get("adapter") or {}).get("vin") or "").strip().upper()
    if not profile_vin:
        return {
            "state": "no-profile-vin",
            "reason": "This profile has no VIN, so a match cannot be checked.",
            "profile_vin": None,
            "connected_vin": live_vin or None,
        }
    if not live_vin:
        return {
            "state": "unknown",
            "reason": "The adapter does not report a VIN, so a match cannot be checked.",
            "profile_vin": profile_vin,
            "connected_vin": None,
        }
    if live_vin == profile_vin:
        return {"state": "match", "reason": "The connected VIN matches this profile.",
                "profile_vin": profile_vin, "connected_vin": live_vin}
    return {
        "state": "mismatch",
        "reason": "The adapter reports a different VIN.",
        "profile_vin": profile_vin,
        "connected_vin": live_vin,
    }


@app.get("/api/devices/{device_id}/vehicle-match")
def api_vehicle_match(device_id: int):
    _device_or_404(device_id)
    return _vehicle_match(device_id)


def _bay_payload(device_id: int) -> dict:
    """One payload for the Bay workspace: catalogue, live values, states."""
    session = manager.get(device_id)
    state = session.state() if session else {}
    meta = state.get("pids_meta") or {}
    adapter = state.get("adapter") or {
        "name": "No adapter",
        "state": "disconnected",
        "protocol": None,
        "voltage": None,
        "voltage_note": "No adapter session is running.",
        "voltage_unavailable": True,
    }
    power = state.get("power") or {"parked": False, "paused_by_voltage": False, "reason": None}
    graph = ((state.get("scheduler") or {}).get("graph")) or {}
    graphs: list[list[str]] = [[], [], [], []]
    for key, slot in graph.items():
        try:
            index = int(slot)
        except (TypeError, ValueError):
            continue
        if 0 <= index < 4 and key not in graphs[index]:
            graphs[index].append(key)
    # The ECU's own support list wins: a PID the vehicle does not answer must
    # never look like a live zero.
    supported_keys: set[str] = set()
    if session is not None:
        try:
            supported_keys = set(session.diagnostics_source().get("supported_pids") or [])
        except Exception:  # noqa: BLE001 -- a source without capabilities is fine
            supported_keys = set()
    rows: list[dict] = []
    for entry in catalog_payload():
        row = dict(entry)
        item = meta.get(entry["key"]) or {}
        supported = entry["key"] in supported_keys if supported_keys else bool(item.get("supported"))
        row.update(
            {
                "supported": supported,
                "pinned": bool(item.get("pinned")),
                "paused": bool(item.get("paused")),
                "graph_slot": item.get("graph_slot"),
                "state": (item.get("state") if supported else "unsupported") or ("live" if supported else "unsupported"),
                "value": item.get("latest") if supported else None,
                "min": item.get("min"),
                "max": item.get("max"),
                "last_ts": item.get("last_ts"),
            }
        )
        rows.append(row)
    if session is None:
        source = "none"
    elif replay_status(device_id).get("active"):
        source = "replay"
    else:
        source = "live"
    return {
        "device_id": int(device_id),
        "source": source,
        "updated_at": db.now(),
        "adapter": adapter,
        "power": power,
        "pids": rows,
        "graphs": graphs,
        "vehicle": _vehicle_label(device_id),
        "vehicle_match": _vehicle_match(device_id),
    }


@app.get("/api/devices/{device_id}/bay")
def api_bay(device_id: int):
    _device_or_404(device_id)
    return _bay_payload(device_id)


@app.post("/api/devices/{device_id}/pids/{key}")
def api_pid_toggle(device_id: int, key: str, body: PidToggleIn):
    _device_or_404(device_id)
    session = manager.get(device_id)
    if session is None:
        raise HTTPException(status_code=409, detail="Start a telemetry session first")
    try:
        if body.pinned is not None:
            session.set_pin(key, body.pinned)
        if body.paused is not None:
            session.set_paused(key, body.paused)
        if "graph_slot" in body.model_fields_set:
            session.set_graph(key, body.graph_slot)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _bay_payload(device_id)


@app.get("/api/devices/{device_id}/diagnostics")
def api_diagnostics(device_id: int):
    _device_or_404(device_id)
    return diagnostics_payload(device_id)


@app.post("/api/devices/{device_id}/console")
def api_console(device_id: int, body: ConsoleIn):
    """Read-only raw request console with an explicit allowlist."""
    _device_or_404(device_id)
    request = "".join(body.request.split()).upper()
    if request not in CONSOLE_ALLOWLIST:
        raise HTTPException(
            status_code=400,
            detail="Only reviewed read-only requests are allowed (Mode 01/02/03/06/07/09/0A).",
        )
    session = manager.get(device_id)
    if session is None:
        raise HTTPException(status_code=409, detail="Start a telemetry session first")
    reader = getattr(session.adapter, "raw_request", None)
    if reader is None:
        return {
            "ok": False,
            "source": "live",
            "request": request,
            "raw": None,
            "note": "This adapter session cannot send raw requests. Use the live cards instead.",
        }
    try:
        raw = reader(request)
    except Exception as exc:  # noqa: BLE001 -- the adapter is external hardware
        return {"ok": False, "source": "live", "request": request, "raw": None, "note": str(exc)}
    return {"ok": True, "source": "live", "request": request, "raw": raw, "note": "Raw adapter reply."}


@app.post("/api/vin/decode")
async def api_vin_decode(body: VinIn):
    """Explicit NHTSA vPIC lookup. Never treated as proof of PID support."""
    vin = body.vin.strip().upper()
    if not re.fullmatch(r"[A-HJ-NPR-Z0-9]{11,17}", vin):
        raise HTTPException(status_code=400, detail="That is not a valid VIN character set")
    note = (
        "A VIN decode does not prove that an OEM PID, trim-specific part or "
        "procedure is supported. Confirm the vehicle by hand."
    )
    url = f"https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json"
    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            response = await client.get(url)
        response.raise_for_status()
        results = (response.json().get("Results") or [{}])[0]
    except Exception:  # noqa: BLE001 -- offline is a normal state here
        return {
            "ok": False,
            "vin": vin,
            "decoded": None,
            "source": "none",
            "note": "NHTSA vPIC did not answer. Enter the vehicle details by hand.",
        }
    decoded = {
        "year": results.get("ModelYear") or None,
        "make": results.get("Make") or None,
        "model": results.get("Model") or None,
        "trim": results.get("Trim") or None,
        "engine": results.get("DisplacementL") and f"{results.get('DisplacementL')} L" or None,
        "body_class": results.get("BodyClass") or None,
        "plant": results.get("PlantCity") or None,
        "note": note,
    }
    return {"ok": True, "vin": vin, "decoded": decoded, "source": "nhtsa-vpic", "note": note}


# ---------------------------------------------------------- fuel map lab ----
#
# Offline, review only. Nothing here can write to a vehicle: a map is imported,
# analysed from recorded samples, and copied into a draft revision that a person
# accepts or rejects cell by cell.


class CellDecisionIn(BaseModel):
    r: int = Field(ge=0, le=255)
    c: int = Field(ge=0, le=255)
    action: str = Field(pattern="^(accept|reject|undo)$")


class RevisionSaveIn(BaseModel):
    label: str = Field(default="", max_length=120)


def _map_or_404(map_id: int) -> dict:
    row = db.get_tune_map(map_id)
    if not row:
        raise HTTPException(status_code=404, detail="Fuel map not found")
    return row


def _revision_or_404(revision_id: int) -> dict:
    row = db.get_tune_revision(revision_id)
    if not row:
        raise HTTPException(status_code=404, detail="Revision not found")
    return row


def _revision_payload(revision: dict) -> dict:
    map_row = _map_or_404(revision["map_id"])
    baseline = map_row["cells"]
    cells = revision["cells"]
    delta: list[list[float]] = []
    changes = 0
    for row_index, row in enumerate(cells):
        out_row = []
        for column, value in enumerate(row):
            base = baseline[row_index][column]
            diff = round(float(value) - float(base), 4)
            out_row.append(diff)
            if abs(diff) > 1e-9:
                changes += 1
        delta.append(out_row)
    export_doc = fuel_map_service.export_payload(map_row, revision)
    # The review table also shows a rejected cell: the value is back at the
    # baseline, but the reviewer must still be able to undo that decision.
    changes = list(export_doc["changes"])
    seen = {(item["r"], item["c"]) for item in changes}
    for key, decision in revision["decisions"].items():
        if decision.get("status") != "rejected":
            continue
        try:
            row_index, column = (int(part) for part in key.split("-"))
        except ValueError:
            continue
        if (row_index, column) in seen:
            continue
        changes.append({
            "r": row_index, "c": column,
            "rpm": decision.get("rpm"), "load": decision.get("load"),
            "old": decision.get("baseline"), "new": baseline[row_index][column],
            "delta_pct": 0.0, "decision": "rejected",
            "evidence": decision.get("evidence"), "reason": decision.get("reason"),
        })
    changes.sort(key=lambda item: (item["r"], item["c"]))
    out = dict(revision)
    out.update({"baseline": baseline, "delta": delta,
                # `changes` is the list the review table renders; the count sits
                # beside it so a badge never has to walk the list.
                "changes": changes, "change_count": len(export_doc["changes"]),
                "rpm_bins": map_row["rpm_bins"], "load_bins": map_row["load_bins"],
                "units": map_row["units"], "calibration_id": map_row["calibration_id"],
                "baseline_sha256": map_row["sha256"]})
    return out


def _ai_region_note(analysis: dict, map_row: dict) -> str | None:
    """Asks the local model what to look at. It never supplies a number."""
    proposed = [cell for cell in analysis["cells"] if cell["state"] == "proposed"]
    if not proposed:
        return None
    regions = ", ".join(
        f"{int(cell['rpm'])} rpm / {cell['load']:g}% load ({cell['delta_pct']:+.1f}%)"
        for cell in proposed[:8]
    )
    context = (
        f"Map {map_row['name']} for calibration {map_row['calibration_id']} "
        f"({map_row['units']}). {analysis['summary']['samples']} log samples. "
        f"Regions the rule layer proposed: {regions}. "
        f"Cells held back: {analysis['summary']['held']}."
    )
    question = (
        "In at most four short sentences, say which of these regions deserve a tuner's "
        "attention and what to check first. Do not give numbers or values. Do not say the "
        "tune is safe."
    )
    try:
        # The note is optional: never let a slow model delay the deterministic
        # analysis for longer than the model timeout T.I.M. is configured with.
        return ai_manager.ask(question, context, timeout=min(4.0, float(getattr(settings, "llm_timeout", 2.5))))
    except Exception:  # noqa: BLE001 -- the model is optional
        return None


@app.get("/api/devices/{device_id}/maps")
def api_maps(device_id: int):
    _device_or_404(device_id)
    maps = db.list_tune_maps(device_id)
    out = []
    for row in maps:
        logs = db.list_tune_logs(row["id"])
        out.append({
            "id": row["id"], "name": row["name"], "format": row["format"],
            "calibration_id": row["calibration_id"], "ecu": row["ecu"],
            "units": row["units"], "value": row["value_name"],
            "rpm_bins": row["rpm_bins"], "load_bins": row["load_bins"],
            "rows": row["rows"], "cols": row["cols"], "logs": len(logs),
            "revisions": len(db.list_tune_revisions(row["id"])),
            "sha256": row["sha256"], "created_at": row["created_at"],
            "limits": row["limits"],
        })
    return {"device_id": device_id, "maps": out}


@app.post("/api/devices/{device_id}/maps")
async def api_import_map(device_id: int, file: UploadFile = File(...), name: str = Form("")):
    _device_or_404(device_id)
    data = await _read_upload(file, 4 * 1024 * 1024, "map file")
    try:
        definition = fuel_map_service.parse_definition(data, fallback_name=file.filename or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if name.strip():
        definition["name"] = name.strip()[:120]
    row = db.add_tune_map(device_id, {
        "name": definition["name"],
        "format": definition["format"],
        "calibration_id": definition["calibration_id"],
        "ecu": definition["ecu"],
        "units": definition["units"],
        "value_name": definition["value"],
        "rpm_bins": definition["rpm_bins"],
        "load_bins": definition["load_bins"],
        "cells": definition["cells"],
        "limits": definition["limits"],
        "definition": definition,
        "sha256": fuel_map_service.definition_hash(definition),
    })
    return {"ok": True, "map": row}


@app.get("/api/maps/{map_id}")
def api_map(map_id: int):
    row = _map_or_404(map_id)
    return {
        "map": row,
        "logs": db.list_tune_logs(map_id),
        "revisions": db.list_tune_revisions(map_id),
        "format_doc": fuel_map_service.MAP_DOC,
        "log_columns": list(fuel_map_service.LOG_COLUMNS),
    }


@app.delete("/api/maps/{map_id}")
def api_delete_map(map_id: int):
    _map_or_404(map_id)
    db.delete_tune_map(map_id)
    return {"ok": True}


@app.post("/api/maps/{map_id}/logs")
async def api_map_log(map_id: int, file: UploadFile = File(...)):
    row = _map_or_404(map_id)
    data = await _read_upload(file, 24 * 1024 * 1024, "log file")
    try:
        samples = fuel_map_service.parse_log(data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log_row = db.add_tune_log(map_id, row["device_id"], file.filename or "log.csv", len(samples), samples)
    coverage = fuel_map_service.coverage_grid(row["rpm_bins"], row["load_bins"], samples)
    return {"ok": True, "log": log_row, "coverage": coverage}


@app.post("/api/maps/{map_id}/analyse")
def api_map_analyse(map_id: int):
    row = _map_or_404(map_id)
    samples = db.tune_samples(map_id)
    analysis = fuel_map_service.analyse(row["definition"] or {
        "calibration_id": row["calibration_id"], "ecu": row["ecu"], "units": row["units"],
        "rpm_bins": row["rpm_bins"], "load_bins": row["load_bins"], "cells": row["cells"],
        "limits": row["limits"],
    }, samples)
    if analysis["summary"]["samples"] == 0:
        analysis["blocked_reason"] = analysis["blocked_reason"] or (
            "No log is attached to this map, so there is nothing to compare against."
        )
    analysis["ai_note"] = _ai_region_note(analysis, row)
    analysis["log_rows"] = analysis["summary"]["samples"]
    analysis["has_logs"] = bool(db.list_tune_logs(map_id))
    return {"ok": True, "analysis": analysis}


@app.post("/api/maps/{map_id}/draft")
def api_map_draft(map_id: int):
    row = _map_or_404(map_id)
    definition = row["definition"] or {
        "calibration_id": row["calibration_id"], "ecu": row["ecu"], "units": row["units"],
        "rpm_bins": row["rpm_bins"], "load_bins": row["load_bins"], "cells": row["cells"],
        "limits": row["limits"],
    }
    samples = db.tune_samples(map_id)
    analysis = fuel_map_service.analyse(definition, samples)
    if analysis["summary"]["samples"] == 0:
        analysis["blocked_reason"] = analysis["blocked_reason"] or (
            "No log is attached to this map, so nothing may change."
        )
    ai_note = _ai_region_note(analysis, row)
    draft = fuel_map_service.build_draft(
        definition, analysis, ai_note,
        sources=fuel_map_service.sources_for_map(map_id, analysis),
    )
    revision = db.add_tune_revision(
        map_id, row["device_id"], draft["cells"], draft["decisions"], [],
        # The draft's analysis carries the logs that informed it; the earlier
        # one does not, and the revision must say where it came from.
        draft["analysis"], ai_note,
        label=f"Draft {row['name']}",
    )
    return {"ok": True, "revision": _revision_payload(revision)}


@app.get("/api/revisions/{revision_id}")
def api_revision(revision_id: int):
    return {"revision": _revision_payload(_revision_or_404(revision_id))}


@app.post("/api/revisions/{revision_id}/cells")
def api_revision_cell(revision_id: int, body: CellDecisionIn):
    revision = _revision_or_404(revision_id)
    if revision["state"] == "saved":
        raise HTTPException(status_code=409, detail="This revision is saved. Undo it by making a new draft")
    map_row = _map_or_404(revision["map_id"])
    try:
        cells, decisions, history = fuel_map_service.decide(
            revision, map_row["cells"], body.r, body.c, body.action
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    updated = db.update_tune_revision(revision_id, {
        "cells": json.dumps(cells),
        "decisions_json": json.dumps(decisions),
        "history_json": json.dumps(history),
    })
    return {"ok": True, "revision": _revision_payload(updated)}


@app.post("/api/revisions/{revision_id}/save")
def api_revision_save(revision_id: int, body: RevisionSaveIn):
    _revision_or_404(revision_id)
    label = body.label.strip()[:120]
    fields: dict = {"state": "saved"}
    if label:
        fields["label"] = label
    updated = db.update_tune_revision(revision_id, fields)
    return {"ok": True, "revision": _revision_payload(updated)}


@app.get("/api/revisions/{revision_id}/export")
def api_revision_export(revision_id: int):
    revision = _revision_or_404(revision_id)
    map_row = _map_or_404(revision["map_id"])
    return {"ok": True, "export": fuel_map_service.export_payload(map_row, revision)}


# ------------------------------------------------- vehicles, modules, captures ----


@app.get("/api/devices/{device_id}/provider")
def api_provider(device_id: int):
    _device_or_404(device_id)
    return provider_registry.status(device_id)


@app.post("/api/devices/{device_id}/provider/switch")
def api_provider_switch(device_id: int):
    _device_or_404(device_id)
    try:
        return provider_registry.switch(device_id)
    except AdapterBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/devices/{device_id}/modules")
def api_modules(device_id: int):
    _device_or_404(device_id)
    return module_scan_service.latest(device_id)


@app.post("/api/devices/{device_id}/modules/scan")
def api_modules_scan(device_id: int):
    _device_or_404(device_id)
    try:
        return module_scan_service.scan(device_id)
    except ReadOnlyViolation as exc:  # pragma: no cover - the guard fires first
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ProviderUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/devices/{device_id}/observed-map")
def api_observed_map(device_id: int, signal: str = "rpm", days: int | None = None,
                     sources: str | None = None):
    _device_or_404(device_id)
    wanted = None
    if sources:
        wanted = {part.strip().lower() for part in sources.split(",") if part.strip()}
    return observed_map.build(device_id, signal, days=days, sources=wanted)


@app.get("/api/devices/{device_id}/captures")
def api_captures(device_id: int):
    _device_or_404(device_id)
    rows = db.list_captures(device_id)
    return {
        "captures": [
            {
                "id": row["id"],
                "device_id": row["device_id"],
                "kind": row["kind"],
                "filename": row["filename"],
                "label": row.get("label") or "",
                "note": row.get("note") or "",
                "samples": row["rows"],
                "created_at": row["created_at"],
                "provider": row["payload"]["provider"],
                "vehicle": row["payload"]["vehicle"],
                "modules": len(row["payload"].get("modules") or []),
            }
            for row in rows
        ]
    }


@app.post("/api/devices/{device_id}/captures")
async def api_capture_upload(
    device_id: int,
    file: UploadFile = File(...),
    label: str = Form(""),
    note: str = Form(""),
    force: bool = Form(False),
):
    _device_or_404(device_id)
    data = await _read_upload(file, 32 * 1024 * 1024, "capture")
    name = file.filename or "capture.json"
    # The profile VIN is the only thing that ties a file to a car. A clear
    # mismatch is refused, so a CR-V drive can never join the HR-V map.
    check = await run_in_threadpool(capture_import.vin_check, device_id, data)
    if check["state"] == "mismatch":
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "reason": "vin-mismatch",
                "retryable": False,
                "detail": (
                    f"This capture belongs to VIN {check['capture_vin']}, but this profile is "
                    f"{check['profile_vin']}. T.I.M. refused it so its samples cannot join the "
                    "wrong observed map."
                ),
                "vin": check,
            },
        )
    if not force:
        duplicate = await run_in_threadpool(db.find_capture_by_sha, device_id, hashlib.sha256(data).hexdigest())
        if duplicate:
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "reason": "duplicate",
                    "retryable": False,
                    "detail": f"This file is already imported as {duplicate['filename']}.",
                    "capture": {"id": duplicate["id"], "filename": duplicate["filename"]},
                },
            )
        if check["state"] == "no-profile-vin":
            return JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "reason": "vin-no-profile",
                    "retryable": True,
                    "detail": (
                        f"This capture carries VIN {check['capture_vin']}, and this vehicle profile "
                        "has no VIN. Add the VIN on the vehicle card, or import again to accept it "
                        "into this vehicle."
                    ),
                    "vin": check,
                },
            )
    try:
        row = await run_in_threadpool(
            capture_import.store, device_id, name, data, label[:80], note[:400]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "capture": {"id": row["id"], "kind": row["kind"], "filename": row["filename"],
                                      "label": row.get("label") or "", "note": row.get("note") or "",
                                      "samples": row["rows"], "vehicle": row["payload"]["vehicle"]}}


class CaptureMetaIn(BaseModel):
    label: str | None = None
    note: str | None = None


@app.patch("/api/captures/{capture_id}")
def api_capture_meta(capture_id: int, body: CaptureMetaIn):
    row = db.update_capture(capture_id, body.label, body.note)
    if row is None:
        raise HTTPException(status_code=404, detail="capture not found")
    return {"ok": True, "capture": {"id": row["id"], "label": row.get("label") or "",
                                      "note": row.get("note") or ""}}


@app.post("/api/devices/{device_id}/captures/{capture_id}/replay")
async def api_capture_replay(device_id: int, capture_id: int, speed: float = 1.0):
    _device_or_404(device_id)
    try:
        session_id = await run_in_threadpool(capture_import.replay_session_for, device_id, capture_id)
        return {"ok": True, "session_id": session_id, **(await replay_session(device_id, session_id, speed))}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/devices/{device_id}/captures/compare")
def api_capture_compare(device_id: int, capture: int, baseline: int):
    _device_or_404(device_id)
    try:
        return capture_import.compare(device_id, capture, baseline)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/captures/{capture_id}")
def api_capture(capture_id: int):
    try:
        return capture_import.detail(capture_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/api/captures/{capture_id}")
def api_capture_delete(capture_id: int):
    row = db.delete_capture(capture_id)
    if row is None:
        raise HTTPException(status_code=404, detail="capture not found")
    # A capture replay session is throwaway data: it goes with the capture.
    for session in db.list_sessions(row["device_id"]):
        if session.get("source_mode") != "capture":
            continue
        if int((session.get("summary") or {}).get("capture_id") or 0) == int(capture_id):
            db.delete_session(int(session["id"]))
    return {"ok": True, "deleted": {"id": row["id"], "device_id": row["device_id"],
                                      "filename": row["filename"], "samples": row["rows"]}}


@app.get("/api/captures/{capture_id}/export")
def api_capture_export(capture_id: int):
    try:
        return capture_import.export(capture_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _scan_summary(scan: dict) -> dict:
    payload = scan["payload"]
    summary = payload.get("summary") or {}
    codes = set()
    for module in payload.get("modules") or []:
        for part in ("stored", "pending", "permanent"):
            for code in (module.get("dtcs") or {}).get(part) or []:
                if isinstance(code, dict) and code.get("code"):
                    codes.add(str(code["code"]).upper())
    return {
        "id": scan["id"],
        "created_at": scan["created_at"],
        "provider_id": scan["provider_id"],
        "answered": int(summary.get("answered") or 0),
        "refused": int(summary.get("refused") or 0),
        "timeout": int(summary.get("timeout") or 0),
        "not_queried": int(summary.get("not_queried") or 0),
        "codes_reported": int(summary.get("faults_reported") or 0),
        "codes": sorted(codes),
    }


@app.get("/api/devices/{device_id}/modules/scans")
def api_module_scans(device_id: int, limit: int = 20):
    _device_or_404(device_id)
    scans = [_scan_summary(row) for row in db.list_module_scans(device_id, limit)]
    # Newest first: each scan is compared with the older scan below it, so the
    # newest row shows what appeared since the previous scan.
    for index, scan in enumerate(scans):
        older = scans[index + 1] if index + 1 < len(scans) else None
        scan["new_codes"] = sorted(set(scan["codes"]) - set(older["codes"])) if older else []
        scan["gone_codes"] = sorted(set(older["codes"]) - set(scan["codes"])) if older else []
    return {"scans": scans}


@app.get("/api/storage")
def api_storage():
    return db.storage_report()


@app.get("/api/fleet")
def api_fleet():
    # Capture counts come from the storage report, which counts rows without
    # parsing every payload just to show a number.
    sizes = {row["device_id"]: row for row in db.storage_report()["devices"]}
    cars = []
    for device in db.list_devices():
        recordings = db.list_recordings(device["id"])
        captures = int((sizes.get(device["id"]) or {}).get("captures") or 0)
        latest = db.latest_module_scan(device["id"])
        scan = _scan_summary(latest) if latest else None
        last = recordings[0] if recordings else None
        cars.append({
            "device_id": device["id"],
            "name": device.get("nickname") or device.get("name"),
            "label": " ".join(str(part) for part in (device.get("year"), device.get("make"), device.get("model")) if part),
            "recordings": len(recordings),
            "captures": captures,
            "last_recording": last.get("started_at") if last else None,
            "last_scan": scan["created_at"] if scan else None,
            "codes_reported": scan["codes_reported"] if scan else None,
            "codes_answered": scan["answered"] if scan else None,
            # A module that refused or timed out was not read either.
            "codes_not_read": (scan["not_queried"] + scan["refused"] + scan["timeout"]) if scan else None,
        })
    return {"cars": cars}


@app.get("/api/devices/{device_id}/export-bundle")
def api_export_bundle(device_id: int):
    device = _device_or_404(device_id)
    captures = []
    for row in db.list_captures(device_id):
        payload = capture_import.redacted_payload(row["payload"])
        captures.append({
            "filename": row["filename"],
            "label": row.get("label") or "",
            "note": row.get("note") or "",
            "kind": row["kind"],
            "created_at": row["created_at"],
            "capture": payload,
        })
    profile = db.get_vehicle(device_id)
    if profile:
        profile = dict(profile)
        # The bundle leaves the machine, so the VIN leaves redacted like a
        # capture does; the stored profile keeps the full VIN.
        profile["vin"] = capture_import.redact_vin(profile.get("vin")) or None
        profile["vin_redacted"] = True
    bundle = {
        "format": "tim-vehicle-bundle/1",
        "device": {key: device.get(key) for key in ("name", "nickname", "year", "make", "model", "engine_code")},
        "vehicle": profile,
        "specs": db.list_vehicle_specs(device_id),
        "maintenance": db.list_maintenance_entries(device_id),
        "maps": db.list_tune_maps(device_id),
        "captures": captures,
        "note": (
            "Every VIN is redacted and no capture is re-imported automatically. "
            "This file is a backup of this vehicle's data, not a tune."
        ),
    }
    return JSONResponse(
        content=bundle,
        headers={"Content-Disposition": f'attachment; filename="tim-vehicle-{device_id}.json"'},
    )


@app.get("/sw.js")
def service_worker():
    path = settings.static_dir / "sw.js"
    return FileResponse(path, media_type="application/javascript")


app.mount("/static", StaticFiles(directory=str(settings.static_dir)), name="static")
