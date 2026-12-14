"""Telemetry and Interface Module (T.I.M.) — offline voice command pipeline."""

from __future__ import annotations

import threading
import uuid
import wave
from pathlib import Path

from app import db
from app.config import settings
from app.services.extensions.obd_simulator import SCENARIOS
from app.services.extensions.tts import play_on_host, render_speech
from app.services.extensions.voice_router import match_part, route
from app.services.features import importable
from app.services.garage_bus import bus
from app.services.orchestrator import take_snapshot
from app.services.query_service import search
from app.services.runtime import schedule
from app.services.spec_service import specs_for_mesh

WHISPER_MODELS = ("tiny.en", "base.en", "small.en")
_host_lock = threading.Lock()
_host_stop = threading.Event()
_host_thread: threading.Thread | None = None
_host_status = {
    "running": False,
    "mode": "ptt",
    "degraded": True,
    "detail": "Push-to-talk is the active input.",
}


def whisper_model_name() -> str:
    stored = db.all_settings().get("whisper_model") or settings.whisper_model
    if stored not in WHISPER_MODELS:
        return "base.en"
    return stored


def transcribe_bytes(data: bytes, suffix: str = ".wav") -> dict:
    if not importable("faster_whisper"):
        return {
            "ok": False,
            "degraded": True,
            "engine": None,
            "transcript": "",
            "detail": "faster-whisper is not installed. Type a command, or install the optional copilot requirements.",
        }
    folder = settings.audio_dir / "inbox"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex}{suffix}"
    path.write_bytes(data)
    if suffix.lower() not in {".wav", ".wave"} and not importable("av"):
        from app.services.features import probe

        if not probe()["ffmpeg"]:
            return {
                "ok": False,
                "degraded": True,
                "engine": "faster-whisper",
                "transcript": "",
                "detail": "ffmpeg is not installed, so this audio container cannot be decoded. Type the command or send WAV.",
            }
    try:
        from faster_whisper import WhisperModel

        device = "cpu"
        compute = "int8"
        try:
            import torch

            if torch.cuda.is_available():
                device = "cuda"
                compute = "float16"
        except Exception:
            device = "cpu"
            compute = "int8"
        model = WhisperModel(whisper_model_name(), device=device, compute_type=compute, local_files_only=True)
        segments, _info = model.transcribe(str(path), language="en", vad_filter=True)
        text = " ".join(segment.text.strip() for segment in segments).strip()
        return {"ok": True, "degraded": False, "engine": "faster-whisper", "transcript": text, "detail": None, "device": device}
    except Exception as exc:
        return {
            "ok": False,
            "degraded": True,
            "engine": "faster-whisper",
            "transcript": "",
            "detail": f"Local speech model is unavailable ({exc.__class__.__name__}). Type a command instead.",
        }


def _answer_part(device_id: int, question: str, mesh: str, spec_query: str) -> tuple[str, int | None, str]:
    specs = specs_for_mesh(device_id, mesh, spec_query or question)
    chosen = [spec for spec in specs if spec.get("verified")] or specs
    if chosen:
        spec = chosen[0]
        unit = f" {spec['unit']}" if spec.get("unit") else ""
        page = spec.get("source_page")
        text = f"{spec['name']} is {spec['value']}{unit}."
        if page:
            text += f" Manual page {page}."
        if spec.get("part_number"):
            text += f" Part {spec['part_number']}."
        return text, page, spec["name"]
    chunks = search(device_id, question, limit=2)
    if chunks:
        clip = " ".join(chunks[0]["text"].split())[:320]
        return clip, chunks[0]["page_num"], question
    return f"No verified spec is stored for {mesh.replace('_', ' ')}.", None, mesh.replace("_", " ")


def _answer_question(device_id: int, question: str) -> tuple[str, dict | None]:
    from app.services.ai_manager import ask
    from app.services.extensions.obd import manager
    from app.services.vehicle import profile_text

    mesh, _torque = match_part(question)
    manual = None
    if mesh:
        text, page, highlight = _answer_part(device_id, question, mesh, mesh.replace("_", " "))
        if page or not text.startswith("No verified"):
            manual = {"type": "manual_sync", "action": "open", "page": page, "highlight": highlight}
            scene = {
                "type": "scene_command",
                "explode": 0.45,
                "view": None,
                "isolate": mesh,
                "focus": mesh,
                "torque_sequence": "bolt" in question.lower() and "head" in question.lower(),
                "highlight": [],
            }
            return text, {"scene": scene, "manual": manual}
    chunks = search(device_id, question, limit=3)
    session = manager.get(device_id)
    pids = (session.latest.get("pids") if session else None) or {}
    dtcs = (session.latest.get("dtcs") if session else None) or []
    device = db.get_device(device_id)
    vehicle = db.get_vehicle(device_id)
    context = [
        profile_text(vehicle, device),
        f"Active DTCs: {', '.join(dtcs) or 'none'}",
        "PIDs: " + ", ".join(f"{key}={value}" for key, value in pids.items() if value is not None),
    ]
    context.extend(f"page {chunk['page_num']}: {chunk['text'][:300]}" for chunk in chunks)
    narrative = ask(question, "\n".join(context))
    if narrative:
        page = chunks[0]["page_num"] if chunks else None
        manual = {"type": "manual_sync", "action": "open", "page": page, "highlight": question[:80]} if page else None
        return narrative, {"manual": manual} if manual else None
    if chunks:
        clip = " ".join(chunks[0]["text"].split())[:320]
        return f"Manual page {chunks[0]['page_num']}. {clip}", {
            "manual": {"type": "manual_sync", "action": "open", "page": chunks[0]["page_num"], "highlight": question[:80]}
        }
    return "I do not have a verified manual passage or live PID for that yet.", None


async def handle_command(device_id: int, text: str, play_local: bool = False) -> dict:
    from app.services.extensions.obd import manager

    routed = route(text)
    intent = routed["intent_type"]
    action = dict(routed["action"])
    response = routed.get("response_text")
    await bus.publish(device_id, {"type": "voice_state", "state": "thinking", "device_id": device_id})

    if intent == "scene":
        await bus.publish(device_id, action)
    elif intent == "manual":
        await bus.publish(device_id, action)
    elif intent == "obd":
        command = action.get("command")
        if command == "pull_codes":
            session = manager.get(device_id)
            codes = list((session.latest.get("dtcs") if session else None) or [])
            response = "No active codes." if not codes else "Active codes: " + ", ".join(codes) + "."
            await bus.publish(device_id, {"type": "dtc_alert", "device_id": device_id, "dtcs": codes, "pids": (session.latest.get("pids") if session else {})})
        elif command == "snapshot":
            diagnosis = await take_snapshot(device_id, "voice")
            response = diagnosis["summary"][:500]
            action["snapshot_id"] = diagnosis["snapshot_id"]
        elif command == "scenario":
            scenario = action.get("scenario")
            if scenario not in SCENARIOS:
                response = "That demo scenario is not available."
            else:
                session = manager.get(device_id)
                if session is None or session.mode != "simulator":
                    await manager.start(device_id, mode="simulator", scenario=scenario)
                else:
                    await manager.set_scenario(device_id, scenario)
                response = f"Demo scenario {scenario.replace('_', ' ')} is running."
        elif command == "clear":
            session = manager.get(device_id)
            if session is None:
                response = "Telemetry is not running, so there is nothing to clear."
            else:
                await manager.clear_faults(device_id)
                response = "Faults cleared in the live session."
    elif intent == "part_spec":
        mesh = action.get("mesh")
        answer, page, highlight = _answer_part(device_id, text, mesh, text)
        response = answer
        scene = action.get("scene") or {}
        manual = action.get("manual") or {}
        if page:
            manual["page"] = page
            manual["highlight"] = highlight
        action["manual"] = manual
        if scene:
            await bus.publish(device_id, scene)
        if manual.get("page"):
            await bus.publish(device_id, manual)
    elif intent in {"diagnostic", "unknown"}:
        answer, extra = _answer_question(device_id, text)
        response = answer
        if extra:
            if extra.get("scene"):
                await bus.publish(device_id, extra["scene"])
                action["scene"] = extra["scene"]
            if extra.get("manual") and extra["manual"].get("page"):
                await bus.publish(device_id, extra["manual"])
                action["manual"] = extra["manual"]

    response = response or "Command complete."
    engine = db.all_settings().get("tts_engine") or "auto"
    try:
        wav = render_speech(response, engine=engine)
    except Exception:
        wav = b""
    audit_id = db.add_voice_log(device_id, text, intent, action, response)
    if wav:
        target = settings.audio_dir / f"{audit_id}.wav"
        target.write_bytes(wav)
        if play_local:
            play_on_host(wav)
    await bus.publish(device_id, {"type": "voice_state", "state": "speaking" if wav else "idle", "device_id": device_id})
    return {
        "ok": True,
        "audit_id": audit_id,
        "transcript": text,
        "intent_type": intent,
        "action": action,
        "response_text": response,
        "audio_url": f"/api/voice/audio/{audit_id}" if wav else None,
    }


def host_status() -> dict:
    with _host_lock:
        return dict(_host_status)


def start_host_listener(device_id: int) -> dict:
    global _host_thread
    if not importable("sounddevice") or not importable("numpy"):
        status = {
            "running": False,
            "mode": "ptt",
            "degraded": True,
            "detail": "sounddevice is not installed. Use the push-to-talk button or the command field.",
        }
        _set_status(status)
        return status
    if not importable("openwakeword"):
        status = {
            "running": False,
            "mode": "ptt",
            "degraded": True,
            "detail": "openWakeWord is not installed. Wake word is off. Use push-to-talk.",
        }
        _set_status(status)
        return status
    with _host_lock:
        if _host_thread and _host_thread.is_alive():
            return dict(_host_status)
        _host_stop.clear()
        _host_thread = threading.Thread(target=_host_loop, args=(device_id,), daemon=True)
        _host_thread.start()
    status = {"running": True, "mode": "wake", "degraded": False, "detail": "Listening for the wake word, then a command."}
    _set_status(status)
    return status


def stop_host_listener() -> dict:
    _host_stop.set()
    status = {"running": False, "mode": "ptt", "degraded": False, "detail": "Host microphone listener stopped."}
    _set_status(status)
    return status


def _set_status(status: dict) -> None:
    global _host_status
    with _host_lock:
        _host_status = dict(status)


def _write_pcm_wav(path: Path, pcm, rate: int) -> None:
    import numpy as np

    samples = np.asarray(pcm, dtype="int16")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())


def _host_loop(device_id: int) -> None:
    try:
        import numpy as np
        import sounddevice as sd
        from openwakeword.model import Model
    except Exception as exc:
        _set_status({"running": False, "mode": "ptt", "degraded": True, "detail": f"Host listener failed to start: {exc}"})
        return
    model = Model()
    rate = 16000
    block = 1280
    armed = False
    frames: list = []
    silence = 0
    try:
        with sd.InputStream(samplerate=rate, channels=1, dtype="int16", blocksize=block) as stream:
            while not _host_stop.is_set():
                audio, _overflow = stream.read(block)
                samples = np.asarray(audio[:, 0], dtype="int16")
                scores = model.predict(samples)
                hot = any(float(score) >= 0.5 for score in scores.values())
                energy = float(np.mean(np.abs(samples.astype("float32"))))
                if hot and not armed:
                    armed = True
                    frames = [samples.copy()]
                    silence = 0
                    continue
                if not armed:
                    continue
                frames.append(samples.copy())
                silence = silence + 1 if energy < 180 else 0
                if silence < 12 and len(frames) < 80:
                    continue
                utterance = np.concatenate(frames)
                armed = False
                frames = []
                inbox = settings.audio_dir / "inbox"
                inbox.mkdir(parents=True, exist_ok=True)
                path = inbox / f"host-{uuid.uuid4().hex}.wav"
                _write_pcm_wav(path, utterance, rate)
                heard = transcribe_bytes(path.read_bytes(), ".wav")
                transcript = (heard.get("transcript") or "").strip()
                if transcript:
                    schedule(handle_command(device_id, transcript))
    except Exception as exc:
        _set_status({"running": False, "mode": "ptt", "degraded": True, "detail": f"Host listener stopped: {exc}"})
