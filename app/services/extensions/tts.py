"""Telemetry and Interface Module (T.I.M.) — local TTS with a PipeWire lead-in pad.

Garage HDMI receivers and PipeWire often clip the first syllable after a stream
starts. Every utterance is 48 kHz stereo PCM with 500 ms of silence in front.
"""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import tempfile
import threading
import wave
from pathlib import Path

SAMPLE_RATE = 48000
LEAD_FRAMES = 24000  # 500 ms at 48 kHz
LEAD_SECONDS = 0.5


def wrap_wav(stereo_pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(stereo_pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        2,
        rate,
        rate * 4,
        4,
        16,
        b"data",
        len(stereo_pcm),
    )
    return header + stereo_pcm


def lead_in_pcm() -> bytes:
    return b"\x00\x00" * (LEAD_FRAMES * 2)


def pcm_to_stereo_48k(raw: bytes, rate: int, channels: int, sampwidth: int) -> bytes:
    if sampwidth == 2:
        count = len(raw) // 2
        samples = list(struct.unpack("<" + "h" * count, raw[: count * 2]))
    elif sampwidth == 1:
        samples = [((byte - 128) << 8) for byte in raw]
    elif sampwidth == 4:
        count = len(raw) // 4
        samples = [max(-32767, min(32767, int(value / 65536))) for value in struct.unpack("<" + "i" * count, raw[: count * 4])]
    else:
        raise ValueError(f"Unsupported sample width: {sampwidth}")
    if channels > 1:
        mono = []
        for index in range(0, len(samples) - channels + 1, channels):
            window = samples[index : index + channels]
            mono.append(int(sum(window) / channels))
        samples = mono
    if not samples:
        samples = [0]
    if rate != SAMPLE_RATE:
        out_len = max(1, int(round(len(samples) * SAMPLE_RATE / rate)))
        span = (len(samples) - 1) / max(1, out_len - 1)
        resized = []
        for index in range(out_len):
            pos = index * span
            left = int(pos)
            frac = pos - left
            a = samples[min(left, len(samples) - 1)]
            b = samples[min(left + 1, len(samples) - 1)]
            resized.append(int(a + (b - a) * frac))
        samples = resized
    stereo = bytearray()
    for sample in samples:
        sample = max(-32767, min(32767, int(sample)))
        stereo += struct.pack("<hh", sample, sample)
    return bytes(stereo)


def _read_wav_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as handle:
        pcm = pcm_to_stereo_48k(handle.readframes(handle.getnframes()), handle.getframerate(), handle.getnchannels(), handle.getsampwidth())
    return pcm


def _try_espeak(text: str) -> bytes | None:
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if not exe:
        return None
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "speech.wav"
        try:
            subprocess.run(
                [exe, "-w", str(target), "-s", "148", text],
                check=True,
                capture_output=True,
                timeout=20,
            )
        except (subprocess.SubprocessError, OSError):
            return None
        if not target.exists() or target.stat().st_size < 44:
            return None
        return _read_wav_pcm(target)


def _try_piper(text: str) -> bytes | None:
    exe = shutil.which("piper")
    if not exe:
        return None
    model = shutil.which("piper") and _find_piper_model()
    if not model:
        return None
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "speech.wav"
        try:
            subprocess.run(
                [exe, "--model", model, "--output_file", str(target)],
                input=text.encode(),
                check=True,
                capture_output=True,
                timeout=30,
            )
        except (subprocess.SubprocessError, OSError):
            return None
        if not target.exists():
            return None
        return _read_wav_pcm(target)


def _find_piper_model() -> str | None:
    roots = [Path.home() / ".local/share/piper", Path("/usr/share/piper")]
    for root in roots:
        if not root.exists():
            continue
        found = next(root.glob("*.onnx"), None)
        if found:
            return str(found)
    return None


def _try_kokoro(text: str) -> bytes | None:
    try:
        from kokoro import KPipeline
    except Exception:
        return None
    try:
        pipeline = KPipeline(lang_code="a")
        audio = None
        for _gs, _ps, chunk in pipeline(text[:400], voice="af_heart"):
            audio = chunk
            break
        if audio is None:
            return None
        samples = [max(-32767, min(32767, int(float(sample) * 32767))) for sample in audio]
        raw = struct.pack("<" + "h" * len(samples), *samples) if samples else b""
        rate = 24000
        return pcm_to_stereo_48k(raw, rate, 1, 2)
    except Exception:
        return None


def synthesize(text: str) -> bytes:
    """Formant fallback used when Piper, Kokoro, and espeak are unavailable."""
    phrase = text.strip() or "T.I.M."
    duration = min(3.2, 0.35 + 0.045 * min(len(phrase), 80))
    count = int(SAMPLE_RATE * duration)
    samples = [0] * count
    chars = phrase[:80]
    for index, char in enumerate(chars):
        freq = 150 + (ord(char) % 27) * 14
        start = int(index * count / max(1, len(chars)))
        length = int(0.04 * SAMPLE_RATE)
        for step in range(length):
            pos = start + step
            if pos >= count:
                break
            env = math.sin(math.pi * step / length)
            samples[pos] += int(7000 * env * math.sin(2 * math.pi * freq * step / SAMPLE_RATE))
    stereo = bytearray()
    for sample in samples:
        sample = max(-32767, min(32767, int(sample)))
        stereo += struct.pack("<hh", sample, sample)
    return bytes(stereo)


def render_speech(text: str, engine: str = "auto") -> bytes:
    spoken = " ".join((text or "").split())
    if len(spoken) > 1200:
        spoken = spoken[:1200]
    body: bytes | None = None
    order = ["piper", "kokoro", "espeak", "synth"] if engine == "auto" else [engine, "synth"]
    for choice in order:
        if choice == "piper":
            body = _try_piper(spoken)
        elif choice == "kokoro":
            body = _try_kokoro(spoken)
        elif choice == "espeak":
            body = _try_espeak(spoken)
        elif choice == "synth":
            body = synthesize(spoken)
        if body:
            break
    if not body:
        body = synthesize(spoken)
    return wrap_wav(lead_in_pcm() + body)


def play_on_host(wav_bytes: bytes) -> str | None:
    """Host playback that barge-in can actually stop.

    This used to spawn a player that nobody reaped and that the barge-in watch
    could not see, so every call leaked one process and one temporary WAV. It
    now goes through play(), which tracks the process, deletes the file and
    honours stop_immediately().
    """
    played = play(wav=wav_bytes)
    return played.get("player")


# ------------------------------------------------------- playback control ----
#
# Barge-in means the mechanic can talk over T.I.M. and be heard at once. The
# active player process is tracked so a speech start ends it inside 100 ms
# instead of letting the sentence finish.

cancel_event = threading.Event()
_playback_lock = threading.Lock()
_playback: dict = {"proc": None, "pid": None, "path": None}
_barge_in_installed = False


def _spawn(player: str, path: str) -> subprocess.Popen:
    command = [player, path]
    if Path(player).name == "aplay":
        command = [player, "-q", path]
    return subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def is_speaking() -> bool:
    """True while a tracked host player process is still running."""
    with _playback_lock:
        proc = _playback.get("proc")
    if proc is None:
        return False
    return proc.poll() is None


def stop_immediately() -> dict:
    """Ends any host playback now: terminate, then kill after a short grace."""
    cancel_event.set()
    with _playback_lock:
        proc = _playback.get("proc")
        pid = _playback.get("pid")
        _playback.update({"proc": None, "pid": None, "path": None})
    stopped = False
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=0.15)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    # Reap the killed player: an unwaited child stays a zombie.
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
            stopped = True
        except Exception:  # noqa: BLE001 -- the process may already be gone
            stopped = False
    return {"stopped": stopped, "pid": pid}


def play(
    wav: bytes | None = None,
    text: str | None = None,
    engine: str = "auto",
    device_id: int | None = None,
) -> dict:
    """Plays speech on the host and tracks it for instant cancellation."""
    # One voice at a time: new speech ends the previous utterance.
    stop_immediately()
    cancel_event.clear()
    if wav is None:
        if not text:
            return {"playing": False, "player": None, "pid": None, "detail": "No speech to play"}
        wav = render_speech(text, engine=engine)
    player = shutil.which("pw-play") or shutil.which("paplay") or shutil.which("aplay")
    if player is None:
        return {
            "playing": False,
            "player": None,
            "pid": None,
            "detail": "No host audio player is installed (pw-play, paplay, or aplay).",
        }
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        handle.write(wav)
        path = handle.name
    if cancel_event.is_set():
        Path(path).unlink(missing_ok=True)
        return {"playing": False, "player": player, "pid": None, "detail": "Cancelled before playback"}
    try:
        proc = _spawn(player, path)
    except OSError as exc:
        Path(path).unlink(missing_ok=True)
        return {"playing": False, "player": player, "pid": None, "detail": str(exc)}
    with _playback_lock:
        _playback.update({"proc": proc, "pid": proc.pid, "path": path})

    def _reap() -> None:
        try:
            proc.wait(timeout=180)
        except Exception:  # noqa: BLE001
            pass
        with _playback_lock:
            if _playback.get("proc") is proc:
                _playback.update({"proc": None, "pid": None, "path": None})
        Path(path).unlink(missing_ok=True)
        if device_id is not None:
            try:
                from app.services import runtime
                from app.services.garage_bus import bus

                runtime.schedule(
                    bus.publish(device_id, {"type": "voice_state", "device_id": int(device_id), "state": "idle"})
                )
            except Exception:  # noqa: BLE001 -- status is best-effort
                pass

    threading.Thread(target=_reap, daemon=True).start()
    return {"playing": True, "player": player, "pid": proc.pid, "device_id": device_id}


def _stop_in_background() -> None:
    """Runs stop_immediately() off the caller's thread.

    Listeners are called from bus.publish() on the event loop, and
    stop_immediately() waits up to 150 ms for the player to exit. Blocking the
    loop there would stall the 8 Hz telemetry poll on every barge-in.
    """
    threading.Thread(target=stop_immediately, daemon=True).start()


def _barge_in_listener(device_id: int, message: dict) -> None:
    """Bus observer: the first frame of speech ends any active playback."""
    try:
        kind = (message or {}).get("type")
        if kind == "vad_speech_start":
            _stop_in_background()
        elif kind == "voice_state" and message.get("state") == "listening" and is_speaking():
            _stop_in_background()
    except Exception:  # noqa: BLE001 -- a listener must never break the bus
        return


def install_barge_in() -> dict:
    """Registers the barge-in listener once. Safe to call from anywhere."""
    global _barge_in_installed
    from app.services.garage_bus import bus

    if not _barge_in_installed:
        bus.add_listener(_barge_in_listener)
        _barge_in_installed = True
    return {"installed": _barge_in_installed, "listener": "vad_speech_start"}
