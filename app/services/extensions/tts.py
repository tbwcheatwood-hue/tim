"""Telemetry and Interface Module (T.I.M.) — local TTS with a PipeWire lead-in pad.

Garage HDMI receivers and PipeWire often clip the first syllable after a stream
starts. Every utterance is 48 kHz stereo PCM with 500 ms of silence in front.
"""

from __future__ import annotations

import asyncio
import math
import re
import shutil
import struct
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Callable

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
    player = shutil.which("pw-play") or shutil.which("paplay") or shutil.which("aplay")
    if not player:
        return None
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        handle.write(wav_bytes)
        path = handle.name
    command = [player, path]
    if Path(player).name == "aplay":
        command = [player, "-q", path]
    subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return player


def split_sentences(text: str) -> list[str]:
    """Split text into sentences. Decimal points such as 4.0 do not break a sentence."""
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", (text or "").strip()) if part.strip()]


class SentenceStreamer:
    """Collect streamed LLM tokens and release each sentence as soon as it finishes."""

    def __init__(self) -> None:
        self._buffer = ""

    def feed(self, token: str) -> list[str]:
        self._buffer += token or ""
        ready: list[str] = []
        while True:
            match = re.search(r"[.!?](?=\s|$)|[\r\n]+", self._buffer)
            if not match:
                break
            end = match.end()
            sentence = self._buffer[:end].strip()
            self._buffer = self._buffer[end:].lstrip()
            if sentence:
                ready.append(sentence)
        return ready

    def flush(self) -> list[str]:
        rest = self._buffer.strip()
        self._buffer = ""
        return [rest] if rest else []


async def speak_stream(
    tokens,
    *,
    engine: str = "auto",
    play: Callable[[bytes], object] | None = None,
) -> list[str]:
    """Synthesize and play each sentence as tokens arrive instead of waiting for the full answer.

    ``tokens`` is an async (or sync) iterable of text pieces. Synthesis and playback
    run in worker threads so the event loop keeps serving telemetry. Missing TTS
    engines degrade to the built-in synth, and any failure is quietly skipped.
    """
    if hasattr(tokens, "__aiter__"):
        iterator = tokens
    else:

        async def _wrap():
            for item in tokens:
                yield item

        iterator = _wrap()
    streamer = SentenceStreamer()
    spoken: list[str] = []

    async def emit(sentence: str) -> None:
        if not sentence.strip():
            return
        try:
            wav = await asyncio.to_thread(render_speech, sentence, engine=engine)
        except Exception:
            return
        spoken.append(sentence)
        if not wav:
            return
        try:
            if play is not None:
                await asyncio.to_thread(play, wav)
            else:
                await asyncio.to_thread(play_on_host, wav)
        except Exception:
            pass

    async for token in iterator:
        if isinstance(token, dict):
            token = token.get("text", "")
        for sentence in streamer.feed(str(token or "")):
            await emit(sentence)
    for sentence in streamer.flush():
        await emit(sentence)
    return spoken
