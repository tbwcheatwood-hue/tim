"""Telemetry and Interface Module (T.I.M.) — optional feature detection."""

from __future__ import annotations

import importlib.util
import shutil


def importable(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def cuda_available() -> bool:
    if not importable("torch"):
        return False
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def probe() -> dict:
    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    return {
        "python_obd": importable("obd"),
        "serial": importable("serial"),
        "faster_whisper": importable("faster_whisper"),
        "openwakeword": importable("openwakeword"),
        "sounddevice": importable("sounddevice"),
        "numpy": importable("numpy"),
        "espeak": bool(espeak),
        "espeak_path": espeak,
        "piper": bool(shutil.which("piper")),
        "kokoro": importable("kokoro"),
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "cuda": cuda_available(),
        "pw_play": bool(shutil.which("pw-play") or shutil.which("paplay") or shutil.which("aplay")),
    }
