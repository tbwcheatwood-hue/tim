"""Telemetry and Interface Module (T.I.M.) — application entrypoint."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import tempfile
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from pypdf import PdfReader
from starlette.background import BackgroundTask

from app import db
from app.config import settings
from app.services import backup_service, runtime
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
from app.services.manual_service import extract_pages, ingest_pdf, manual_path
from app.services.orchestrator import take_snapshot
from app.services.query_service import index_pages, search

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


class FigureIn(BaseModel):
    manual_id: int
    title: str = "Diagram"
    page_index: int = 0
    printed_page: str | None = None
    crop: dict = Field(default_factory=dict)
    legend: list[dict] = Field(default_factory=list)
    notes: str = ""


class FigurePatch(BaseModel):
    title: str | None = None
    page_index: int | None = None
    printed_page: str | None = None
    crop: dict | None = None
    legend: list[dict] | None = None
    notes: str | None = None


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


@app.get("/")
def home(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {"devices": db.list_devices(), "app_name": settings.app_name, "app_short": settings.app_short},
    )


@app.get("/devices/{device_id}")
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


@app.get("/devices/{device_id}/hud")
def legacy_hud(device_id: int):
    _device_or_404(device_id)
    return RedirectResponse(url=f"/devices/{device_id}", status_code=307)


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
        {
            "app_name": settings.app_name,
            "settings": db.all_settings(),
            "features": probe(),
            "data_dir": str(settings.data_dir),
            "counts": backup_service.data_counts(),
        },
    )


@app.get("/api/backup")
def api_backup():
    """One zip with the database, manuals, figures, specs, and snapshots."""
    target, _manifest = backup_service.write_backup_file()
    return FileResponse(
        target,
        media_type="application/zip",
        filename=backup_service.backup_filename(),
        background=BackgroundTask(target.unlink, missing_ok=True),
    )


@app.post("/api/backup/restore")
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
    return get_dtc(code)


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
        "manuals": _manuals_payload(device_id),
        "specs": db.list_specs(device_id),
        "figures": [_figure_payload(figure) for figure in db.list_figures(device_id)],
        "telemetry": manager.get(device_id).state() if manager.get(device_id) else {"running": False, "scenarios": SCENARIOS},
    }


@app.patch("/api/devices/{device_id}")
def api_patch_device(device_id: int, body: DevicePatch):
    _device_or_404(device_id)
    return db.update_device(device_id, body.model_dump(exclude_none=True))


def _remove_device_files(device_id: int, audio_ids: list[int]) -> None:
    for folder in (settings.upload_dir / str(device_id), settings.model_dir / str(device_id)):
        shutil.rmtree(folder, ignore_errors=True)
    for audit_id in audio_ids:
        (settings.audio_dir / f"{audit_id}.wav").unlink(missing_ok=True)


@app.delete("/api/devices/{device_id}")
async def api_delete_device(device_id: int):
    _device_or_404(device_id)
    await manager.stop(device_id)
    audio_ids = db.delete_device(device_id)
    _remove_device_files(device_id, audio_ids)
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
    return _manuals_payload(device_id)


@app.post("/api/devices/{device_id}/manuals")
async def api_upload_manual(device_id: int, file: UploadFile = File(...)):
    _device_or_404(device_id)
    data = await file.read()
    try:
        # Parsing and indexing a large PDF must not stall telemetry or other routes.
        return await asyncio.to_thread(ingest_pdf, device_id, file.filename or "manual.pdf", data)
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


@app.get("/api/devices/{device_id}/figures")
def api_figures(device_id: int):
    _device_or_404(device_id)
    return [_figure_payload(figure) for figure in db.list_figures(device_id)]


@app.post("/api/devices/{device_id}/figures")
def api_add_figure(device_id: int, body: FigureIn):
    _device_or_404(device_id)
    manual = db.get_manual(body.manual_id)
    if not manual or manual["device_id"] != device_id:
        raise HTTPException(status_code=400, detail="That manual does not belong to this device")
    if manual["page_count"] and not 0 <= body.page_index < manual["page_count"]:
        raise HTTPException(status_code=400, detail="That page is outside the manual")
    figure = db.add_figure(
        device_id,
        manual["id"],
        body.title,
        body.page_index,
        body.printed_page,
        body.crop,
        body.legend,
        body.notes,
    )
    return _figure_payload(figure)


@app.get("/api/figures/{figure_id}")
def api_figure(figure_id: int):
    figure = db.get_figure(figure_id)
    if not figure:
        raise HTTPException(status_code=404, detail="Figure not found")
    return _figure_payload(figure)


@app.patch("/api/figures/{figure_id}")
def api_patch_figure(figure_id: int, body: FigurePatch):
    figure = db.get_figure(figure_id)
    if not figure:
        raise HTTPException(status_code=404, detail="Figure not found")
    fields = body.model_dump(exclude_none=True)
    if "page_index" in fields:
        manual = db.get_manual(figure["manual_id"])
        if manual and manual["page_count"] and not 0 <= int(fields["page_index"]) < manual["page_count"]:
            raise HTTPException(status_code=400, detail="That page is outside the manual")
    return _figure_payload(db.update_figure(figure_id, fields))


@app.delete("/api/figures/{figure_id}")
def api_delete_figure(figure_id: int):
    if not db.get_figure(figure_id):
        raise HTTPException(status_code=404, detail="Figure not found")
    db.delete_figure(figure_id)
    return {"ok": True}


CAPTION_WORDS = ("exploded", "figure", "diagram", "illustration", "assembly", "view")


@app.get("/api/devices/{device_id}/pages/suggest")
def api_suggest_pages(device_id: int, q: str = "", manual_id: int | None = None, limit: int = 8):
    """Candidate pages from captions and searchable text. The user confirms the page."""
    _device_or_404(device_id)
    query = (q or "").strip() or "exploded view figure diagram"
    suggestions: list[dict] = []
    seen: set[tuple[int, int]] = set()
    for item in search(device_id, query, limit=max(12, limit * 4)):
        if manual_id and item["manual_id"] != manual_id:
            continue
        key = (item["manual_id"], item["page_num"])
        if key in seen:
            continue
        seen.add(key)
        text = " ".join((item["text"] or "").split())
        caption = any(word in text.lower() for word in CAPTION_WORDS)
        suggestions.append(
            {
                "manual_id": item["manual_id"],
                "page_index": max(0, item["page_num"] - 1),
                "page_num": item["page_num"],
                "snippet": text[:220],
                "score": item["score"],
                "reason": "Caption or figure text" if caption else "Text match",
            }
        )
        if len(suggestions) >= limit:
            break
    return {"query": query, "suggestions": suggestions}


@app.get("/api/devices/{device_id}/legend")
def api_legend(device_id: int, q: str = "", manual_id: int | None = None, limit: int = 12):
    """Documented legend entries only. Nothing is invented for an undocumented callout."""
    _device_or_404(device_id)
    needle = (q or "").strip().lower()
    entries: list[dict] = []
    for spec in db.list_specs(device_id):
        if manual_id and spec.get("manual_id") != manual_id:
            continue
        haystack = f"{spec['name']} {spec.get('part_number') or ''}".lower()
        if needle and needle not in haystack:
            continue
        entries.append(
            {
                "label": spec["name"],
                "entry": f"{spec['name']}: {spec['value']} {spec.get('unit') or ''}".strip(),
                "part_number": spec.get("part_number") or "",
                "page_index": (spec["source_page"] - 1) if spec.get("source_page") else None,
                "source": "verified spec" if spec.get("verified") else "unverified spec",
            }
        )
    if needle:
        for item in search(device_id, needle, limit=limit):
            if manual_id and item["manual_id"] != manual_id:
                continue
            line = " ".join((item["text"] or "").split())[:160]
            entries.append(
                {
                    "label": line[:60],
                    "entry": line,
                    "part_number": "",
                    "page_index": max(0, item["page_num"] - 1),
                    "source": "manual text",
                }
            )
    return {"entries": entries[:limit]}


@app.get("/api/devices/{device_id}/manual-match")
def api_manual_match(device_id: int, q: str = ""):
    """A verified page link, or candidate pages when no verified match exists."""
    _device_or_404(device_id)
    needle = (q or "").strip().lower()
    for spec in db.list_specs(device_id):
        if not (spec.get("verified") and spec.get("source_page") and spec.get("manual_id")):
            continue
        name = spec["name"].lower()
        if not needle or needle in name or name in needle or needle.replace("_", " ") in name:
            manual = db.get_manual(spec["manual_id"])
            if not manual or manual["device_id"] != device_id or not manual_path(manual).exists():
                continue
            if manual["page_count"] and spec["source_page"] > manual["page_count"]:
                continue
            return {
                "match": {
                    "manual_id": spec["manual_id"],
                    "manual_filename": manual["filename"],
                    "page_index": max(0, spec["source_page"] - 1),
                    "label": spec["name"],
                    "part_number": spec.get("part_number"),
                },
                "suggestions": [],
            }
    return {"match": None, "suggestions": search(device_id, q or "exploded view", limit=5)}


def _relink_manual_sync(manual: dict, data: bytes, confirm_page_count: bool) -> dict:
    """Check and store a replacement PDF. Runs in a worker thread."""
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="The replacement must be a PDF file")
    try:
        count = len(PdfReader(BytesIO(data)).pages)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="The replacement PDF could not be read") from exc
    digest = hashlib.sha256(data).hexdigest()
    original = manual.get("sha256")
    # A manual saved before hashes were kept can only be checked by page count.
    matches = digest == original if original else count == manual["page_count"]
    if not matches and not confirm_page_count:
        if count != manual["page_count"]:
            detail = (
                f"The replacement has {count} pages. This manual has {manual['page_count']}. "
                "Confirm to replace it anyway."
            )
        else:
            detail = (
                "The replacement has the same page count but different content from the original manual. "
                "Confirm to replace it anyway."
            )
        raise HTTPException(status_code=409, detail=detail)
    path = manual_path(manual)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    pages = extract_pages(path)
    db.replace_pages(manual["id"], pages)
    db.update_manual_pages(manual["id"], len(pages))
    index_pages(manual["device_id"], manual["id"], pages)
    db.set_manual_file(manual["id"], manual["stored_name"], len(pages), digest)
    adjusted = db.clamp_figures(manual["device_id"], manual["id"], len(pages))
    return {
        "manual": _manual_payload(db.get_manual(manual["id"])),
        "verified": matches,
        "page_count": len(pages),
        "expected_page_count": manual["page_count"],
        "adjusted_figures": adjusted,
    }


@app.post("/api/manuals/{manual_id}/relink")
async def api_relink_manual(manual_id: int, file: UploadFile = File(...), confirm_page_count: bool = False):
    """Put a replacement PDF in place of a missing one, and check it first."""
    manual = db.get_manual(manual_id)
    if not manual:
        raise HTTPException(status_code=404, detail="Manual not found")
    data = await file.read()
    return await asyncio.to_thread(_relink_manual_sync, manual, data, confirm_page_count)


@app.delete("/api/manuals/{manual_id}")
def api_delete_manual(manual_id: int):
    """Remove one manual with its saved diagrams and search pages."""
    manual = db.get_manual(manual_id)
    if not manual:
        raise HTTPException(status_code=404, detail="Manual not found")
    path = manual_path(manual)
    db.delete_manual(manual_id)
    path.unlink(missing_ok=True)
    return {"ok": True}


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
