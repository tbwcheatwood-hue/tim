"""Telemetry and Interface Module (T.I.M.) — offline voice command pipeline.

Garage audio is hostile: compressors, impacts, and fans sit only a few dB below
a human voice. The gate here is therefore calibrated against the room instead of
fixed, and keeps a hangover so a phrase's tail is never cut off.
"""

from __future__ import annotations

import math
import struct
import threading
import time
import uuid
import wave
from pathlib import Path

from app import db
from app.config import settings
from app.services.diagnostic_service import advance_tree, current_tree
from app.services.extensions.obd_simulator import SCENARIOS
from app.services.extensions.tts import install_barge_in, play, play_on_host, render_speech
from app.services.extensions.voice_router import match_part, route
from app.services.features import importable
from app.services.garage_bus import bus
from app.services.orchestrator import take_snapshot
from app.services.query_service import search
from app.services.runtime import schedule
from app.services.spec_service import specs_for_mesh

WHISPER_MODELS = ("tiny.en", "base.en", "small.en")
VOICE_MODES = ("push_to_talk", "hands_free_wake")
SILENCE_DBFS = -120.0

_host_lock = threading.Lock()
_host_stop = threading.Event()
_host_thread: threading.Thread | None = None
_host_status = {
    "running": False,
    # Short names stay for existing clients: 'ptt' or 'wake'. The configured
    # value is reported separately as voice_mode (push_to_talk|hands_free_wake).
    "mode": "ptt",
    "voice_mode": "push_to_talk",
    "degraded": True,
    "detail": "Push-to-talk is the active input.",
    "level_db": None,
    "vad": False,
    "wake_phrase": "hey tim",
    "noise_floor_dbfs": None,
}


def _short_mode(mode: str) -> str:
    return "wake" if mode == "hands_free_wake" else "ptt"


# ------------------------------------------------------------------ DSP ----


def dbfs(values) -> float:
    """RMS level in dBFS for 16-bit integer samples (0 dBFS = full scale)."""
    samples = list(values)
    if not samples:
        return SILENCE_DBFS
    total = 0.0
    for value in samples:
        total += float(value) * float(value)
    rms = math.sqrt(total / len(samples))
    if rms <= 0.0:
        return SILENCE_DBFS
    level = 20.0 * math.log10(rms / 32768.0)
    return round(max(SILENCE_DBFS, min(0.0, level)), 2)


def rms_dbfs(frames) -> float:
    """Accepts raw 16-bit little-endian mono PCM bytes or a sample sequence."""
    if isinstance(frames, (bytes, bytearray, memoryview)):
        raw = bytes(frames)
        count = len(raw) // 2
        if not count:
            return SILENCE_DBFS
        return dbfs(struct.unpack("<" + "h" * count, raw[: count * 2]))
    return dbfs(frames)


class VAD:
    """Adaptive gate with a hangover so a phrase's tail stays part of the phrase."""

    def __init__(self, floor_dbfs: float = -42.0, hangover_ms: int = 600, sample_rate: int = 16000) -> None:
        self.sample_rate = int(sample_rate)
        self.floor_dbfs = float(floor_dbfs)
        self.hangover_ms = max(0, int(hangover_ms))
        self.calibrated = False
        self._last_speech: float | None = None
        self._last: dict | None = None

    def calibrate(self, levels, seconds: float = 2.0) -> float:
        """Sets the gate 8 dB above the shop's ambient level."""
        values = [float(level) for level in levels if level is not None]
        if values:
            ambient = sum(values) / len(values)
            self.floor_dbfs = max(-60.0, min(-20.0, ambient + 8.0))
            self.calibrated = True
        del seconds
        return self.floor_dbfs

    def state(self, level_db: float, now_ms: float | None = None) -> dict:
        now = time.monotonic() * 1000.0 if now_ms is None else float(now_ms)
        loud = float(level_db) >= self.floor_dbfs
        if loud:
            self._last_speech = now
        hangover = (
            self._last_speech is not None
            and (now - self._last_speech) < self.hangover_ms
            and not loud
        )
        self._last = {
            "db": round(float(level_db), 2),
            "speech": bool(loud or hangover),
            "loud": bool(loud),
            "hangover_active": bool(hangover),
            "floor_dbfs": round(self.floor_dbfs, 2),
        }
        return dict(self._last)

    def reset(self) -> None:
        self._last_speech = None
        self._last = None


def vad_settings() -> dict:
    """Live voice settings: stored values win, then the environment defaults."""
    stored = db.all_settings()
    mode = (stored.get("voice_mode") or settings.voice_mode or "").strip()
    if mode not in VOICE_MODES:
        mode = "push_to_talk"
    try:
        floor = float(stored.get("vad_floor_dbfs") or settings.vad_floor_dbfs)
    except (TypeError, ValueError):
        floor = -42.0
    try:
        hangover = int(float(stored.get("vad_hangover_ms") or settings.vad_hangover_ms))
    except (TypeError, ValueError):
        hangover = 600
    phrase = (stored.get("wake_phrase") or settings.wake_phrase or "hey tim").strip() or "hey tim"
    return {
        "mode": mode,
        "floor_dbfs": max(-60.0, min(-20.0, floor)),
        "hangover_ms": max(0, min(3000, hangover)),
        "wake_phrase": phrase,
        "ambient_seconds": float(settings.ambient_sample_seconds or 2.0),
    }


def set_vad_settings(
    mode: str | None = None,
    floor_dbfs: float | None = None,
    hangover_ms: int | None = None,
    wake_phrase: str | None = None,
) -> dict:
    """Persists voice settings and returns the merged result."""
    if mode is not None:
        if mode not in VOICE_MODES:
            raise ValueError("mode must be push_to_talk or hands_free_wake")
        db.set_setting("voice_mode", mode)
    if floor_dbfs is not None:
        db.set_setting("vad_floor_dbfs", str(max(-60.0, min(-20.0, float(floor_dbfs)))))
    if hangover_ms is not None:
        db.set_setting("vad_hangover_ms", str(max(0, min(3000, int(hangover_ms)))))
    if wake_phrase is not None:
        db.set_setting("wake_phrase", wake_phrase.strip() or "hey tim")
    return vad_settings()


def audio_level(data: bytes) -> float:
    """dBFS of one chunk of 16-bit PCM, for the live meter."""
    return rms_dbfs(data)


def calibrate_ambient(seconds: float = 2.0) -> dict:
    """Samples the default input and stores a noise floor 8 dB above it."""
    if not importable("sounddevice") or not importable("numpy"):
        return {
            "ok": False,
            "detail": "sounddevice and numpy are not installed, so the noise floor stays at the configured value.",
        }
    try:
        import numpy as np
        import sounddevice as sd
    except Exception as exc:  # noqa: BLE001 -- optional dependency
        return {"ok": False, "detail": f"Microphone support is unavailable ({exc.__class__.__name__})."}
    rate = 16000
    block = 1280
    blocks = max(1, int(round(max(0.2, seconds) * rate / block)))
    levels: list[float] = []
    try:
        with sd.InputStream(samplerate=rate, channels=1, dtype="int16", blocksize=block) as stream:
            for _ in range(blocks):
                audio, _overflow = stream.read(block)
                levels.append(rms_dbfs(np.asarray(audio[:, 0], dtype="int16").tobytes()))
    except Exception as exc:  # noqa: BLE001 -- a missing mic is a normal state
        return {"ok": False, "detail": f"Could not open the microphone ({exc.__class__.__name__})."}
    if not levels:
        return {"ok": False, "detail": "No audio arrived from the microphone."}
    ambient = sum(levels) / len(levels)
    floor = max(-60.0, min(-20.0, ambient + 8.0))
    set_vad_settings(floor_dbfs=floor)
    return {
        "ok": True,
        "ambient_db": round(ambient, 2),
        "floor_dbfs": round(floor, 2),
        "samples": len(levels),
        "detail": "Noise floor calibrated.",
    }


# -------------------------------------------------------------- captioning ----


def _publish(device_id: int, message: dict) -> None:
    """Publishes from any thread; drops the update when no loop is running."""
    try:
        schedule(bus.publish(device_id, message))
    except Exception:  # noqa: BLE001 -- status publishing is best-effort
        return


def _emit_state(device_id: int, state: str, mode: str, level_db: float | None, vad: bool) -> None:
    _publish(device_id, {
        "type": "voice_state",
        "device_id": int(device_id),
        "state": state,
        "mode": mode,
        "level_db": None if level_db is None else round(float(level_db), 2),
        "vad": bool(vad),
    })


def _caption(device_id: int, text: str, final: bool) -> None:
    _publish(device_id, {
        "type": "voice.caption",
        "device_id": int(device_id),
        "text": text,
        "final": bool(final),
    })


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
    try:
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
    finally:
        # The clip is transient: without this the inbox grew by one file per utterance.
        path.unlink(missing_ok=True)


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


def _tree_answer(payload: dict) -> str:
    step = payload.get("step") or {}
    if payload.get("status") == "complete":
        return f"{payload.get('code')}: tree complete. " + (step.get("instruction") or "")
    text = f"{step.get('title', 'Step')}. {step.get('instruction') or ''}".strip()
    if step.get("torque_spec"):
        text += f" Torque spec: {step['torque_spec']}."
    return text


async def handle_command(device_id: int, text: str, play_local: bool = False) -> dict:
    from app.services.extensions.obd import manager

    try:
        install_barge_in()
    except Exception:  # noqa: BLE001 -- barge-in is an enhancement, never a blocker
        pass

    routed = route(text)
    intent = routed["intent_type"]
    action = dict(routed["action"])
    response = routed.get("response_text")
    await bus.publish(device_id, {"type": "voice_state", "state": "thinking", "device_id": device_id})

    if intent == "scene":
        await bus.publish(device_id, action)
        lab = action.get("lab3d")
        if lab:
            await bus.publish(device_id, {
                "type": "lab3d.command",
                "device_id": device_id,
                "action": lab.get("command", "focus"),
                "part_id": lab.get("part_id"),
                "explode": float(lab.get("explode") or 0.0),
                "fault_level": "warning",
            })
    elif intent == "lab3d":
        command = action.get("command") or "focus"
        await bus.publish(device_id, {
            "type": "lab3d.command",
            "device_id": device_id,
            "action": "reset" if command == "reset" else command,
            "part_id": action.get("part_id"),
            "explode": float(action.get("explode") or 0.0),
            "fault_level": "warning",
        })
        response = routed.get("response_text") or f"{command} applied."
    elif intent == "diagnostic_tree":
        command = action.get("command")
        if action.get("type") == "tree_repeat" or command == "repeat":
            payload = current_tree(device_id)
            if payload is None:
                mesh = match_part(text)[0] or "cylinder_head"
                answer, page, highlight = _answer_part(device_id, text, mesh, text)
                response = answer
                if page:
                    await bus.publish(device_id, {"type": "manual_sync", "device_id": device_id, "action": "open", "page": page, "highlight": highlight})
            else:
                step = payload.get("step") or {}
                torque = step.get("torque_spec")
                response = f"Torque spec: {torque}." if torque else (step.get("instruction") or step.get("title") or "No step is active.")
        else:
            try:
                payload = advance_tree(device_id, command)
                response = _tree_answer(payload)
            except ValueError:
                response = "No diagnostic tree is running for this vehicle."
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
                try:
                    if session is None or session.mode != "simulator":
                        await manager.start(device_id, mode="simulator", scenario=scenario)
                    else:
                        await manager.set_scenario(device_id, scenario)
                except RuntimeError as exc:
                    response = str(exc) + "."
                else:
                    response = f"Demo scenario {scenario.replace('_', ' ')} is running."
        elif command == "clear":
            session = manager.get(device_id)
            if session is None:
                response = "Telemetry is not running, so there is nothing to clear."
            else:
                try:
                    await manager.clear_faults(device_id)
                except RuntimeError as exc:
                    response = str(exc) + "."
                else:
                    response = "Faults cleared in the live session."
        elif command == "record_start":
            from app.services.extensions.obd import start_recording

            device = db.get_device(device_id) or {}
            started = start_recording(device_id, f"Voice recording on {device.get('name') or 'this vehicle'}")
            action["session_id"] = started.get("session_id")
            response = f"Recording. {started.get('samples', 0)} samples stored so far."
        elif command == "record_stop":
            from app.services.extensions.obd import stop_recording

            stopped = stop_recording()
            action["session_id"] = stopped.get("session_id")
            response = f"Recording stopped at {stopped.get('samples', 0)} samples."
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
            played = play(wav=wav, device_id=device_id)
            if not played.get("playing"):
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


# ------------------------------------------------------------ host listener ----


def host_status() -> dict:
    with _host_lock:
        return dict(_host_status)


def _set_status(status: dict) -> None:
    global _host_status
    with _host_lock:
        merged = dict(_host_status)
        merged.update(status)
        _host_status = merged


def start_host_listener(device_id: int) -> dict:
    """Starts the microphone pipeline in whichever mode the shop selected."""
    global _host_thread
    config = vad_settings()
    mode = config["mode"]
    if not importable("sounddevice") or not importable("numpy"):
        status = {
            "running": False,
            "mode": _short_mode(mode),
            "voice_mode": mode,
            "degraded": True,
            "detail": "sounddevice is not installed. Use the push-to-talk button or the command field.",
            "wake_phrase": config["wake_phrase"],
            "noise_floor_dbfs": config["floor_dbfs"],
        }
        _set_status(status)
        return host_status()
    if mode == "hands_free_wake" and not importable("openwakeword"):
        status = {
            "running": False,
            "mode": _short_mode(mode),
            "voice_mode": mode,
            "degraded": True,
            "detail": "openWakeWord is not installed. Wake word is off. Switch to push-to-talk.",
            "wake_phrase": config["wake_phrase"],
            "noise_floor_dbfs": config["floor_dbfs"],
        }
        _set_status(status)
        return host_status()
    with _host_lock:
        if _host_thread and _host_thread.is_alive():
            return dict(_host_status)
        _host_stop.clear()
        _host_thread = threading.Thread(target=_host_loop, args=(device_id,), daemon=True)
        _host_thread.start()
    detail = (
        f"Listening for '{config['wake_phrase']}', then a command."
        if mode == "hands_free_wake"
        else "Listening for speech at the calibrated floor."
    )
    _set_status({
        "running": True,
        "mode": _short_mode(mode),
        "voice_mode": mode,
        "degraded": False,
        "detail": detail,
        "wake_phrase": config["wake_phrase"],
        "noise_floor_dbfs": config["floor_dbfs"],
        "vad": False,
    })
    return host_status()


def stop_host_listener() -> dict:
    global _host_thread
    _host_stop.set()
    thread = _host_thread
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        # The microphone block is about 80 ms long: wait for it so a restart
        # never runs two input streams at once and shutdown leaves no reader.
        thread.join(timeout=1.0)
    with _host_lock:
        if _host_thread is not None and not _host_thread.is_alive():
            _host_thread = None
    _set_status({
        "running": False,
        "degraded": False,
        "detail": "Host microphone listener stopped.",
        "vad": False,
    })
    return host_status()


def _write_pcm_wav(path: Path, pcm, rate: int) -> None:
    import numpy as np

    samples = np.asarray(pcm, dtype="int16")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())


def _wake_hit(scores: dict, phrase: str) -> bool:
    """True when an installed wake model fires. Models that match the phrase win."""
    if not scores:
        return False
    words = [word for word in phrase.lower().split() if word]
    matching = {name: score for name, score in scores.items() if any(word in name.lower() for word in words)}
    pool = matching or scores
    return any(float(score) >= 0.5 for score in pool.values())


def _host_loop(device_id: int) -> None:
    try:
        import numpy as np
        import sounddevice as sd
    except Exception as exc:  # noqa: BLE001 -- optional dependency
        _set_status({"running": False, "degraded": True, "detail": f"Host listener failed to start: {exc}"})
        return

    config = vad_settings()
    mode = config["mode"]
    wake_model = None
    if mode == "hands_free_wake":
        try:
            from openwakeword.model import Model

            wake_model = Model()
        except Exception as exc:  # noqa: BLE001 -- optional dependency
            _set_status({
                "running": False,
                "mode": _short_mode(mode),
                "voice_mode": mode,
                "degraded": True,
                "detail": f"Wake word failed to load ({exc.__class__.__name__}). Switch to push-to-talk.",
            })
            return

    vad = VAD(config["floor_dbfs"], config["hangover_ms"])
    rate = 16000
    block = 1280
    inbox = settings.audio_dir / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    calibration_blocks = max(1, int(round(max(0.2, config["ambient_seconds"]) * rate / block)))
    ambient: list[float] = []
    calibrating = True
    armed = mode == "push_to_talk"
    speaking = False
    frames: list = []
    last_emit = 0.0

    def emit(state: str, level: float | None, vad_state: dict | None, force: bool = False) -> None:
        nonlocal last_emit
        now = time.monotonic()
        if not force and (now - last_emit) < 0.4:
            return
        last_emit = now
        _emit_state(device_id, state, mode, level, bool((vad_state or {}).get("speech")))
        _set_status({
            "running": True,
            "mode": _short_mode(mode),
            "voice_mode": mode,
            "degraded": False,
            "detail": host_status().get("detail") or "Listening.",
            "level_db": None if level is None else round(float(level), 2),
            "vad": bool((vad_state or {}).get("speech")),
            "wake_phrase": config["wake_phrase"],
            "noise_floor_dbfs": round(vad.floor_dbfs, 2),
        })

    try:
        with sd.InputStream(samplerate=rate, channels=1, dtype="int16", blocksize=block) as stream:
            while not _host_stop.is_set():
                audio, _overflow = stream.read(block)
                samples = np.asarray(audio[:, 0], dtype="int16")
                level = rms_dbfs(samples.tobytes())

                if calibrating:
                    ambient.append(level)
                    if len(ambient) >= calibration_blocks:
                        vad.calibrate(ambient, config["ambient_seconds"])
                        calibrating = False
                        emit("listening", level, vad.state(level), force=True)
                    else:
                        _set_status({
                            "running": True,
                            "detail": "Calibrating the shop noise floor.",
                            "level_db": round(float(level), 2),
                            "vad": False,
                        })
                    continue

                state = vad.state(level)

                if wake_model is not None and not armed:
                    if _wake_hit(wake_model.predict(samples), config["wake_phrase"]):
                        armed = True
                        speaking = False
                        frames = []
                        _caption(device_id, "Wake phrase heard. Listening.", final=False)
                        emit("listening", level, state, force=True)
                    else:
                        emit("idle", level, state)
                    continue

                if not armed:
                    continue

                if state["loud"] and not speaking:
                    speaking = True
                    _publish(device_id, {
                        "type": "vad_speech_start",
                        "device_id": int(device_id),
                        "level_db": round(float(level), 2),
                    })

                if state["speech"]:
                    frames.append(samples.copy())
                    emit("listening", level, state)
                    continue

                if not speaking:
                    emit("listening", level, state)
                    continue

                # The hangover expired: close the utterance and transcribe it.
                speaking = False
                utterance = frames
                frames = []
                if mode == "hands_free_wake":
                    armed = False
                if len(utterance) <= 4:
                    emit("idle", level, state, force=True)
                    continue
                emit("transcribing", level, state, force=True)
                _caption(device_id, "Transcribing...", final=False)
                path = inbox / f"host-{uuid.uuid4().hex}.wav"
                _write_pcm_wav(path, np.concatenate(utterance), rate)
                heard = transcribe_bytes(path.read_bytes(), ".wav")
                path.unlink(missing_ok=True)
                transcript = (heard.get("transcript") or "").strip()
                if transcript:
                    _caption(device_id, transcript, final=True)
                    schedule(handle_command(device_id, transcript))
                else:
                    _caption(device_id, heard.get("detail") or "No transcript.", final=True)
                    emit("idle", level, state, force=True)
    except Exception as exc:  # noqa: BLE001 -- microphone teardown is normal
        _set_status({
            "running": False,
            "mode": _short_mode(mode),
            "voice_mode": mode,
            "degraded": True,
            "detail": f"Host listener stopped: {exc}",
            "vad": False,
        })
