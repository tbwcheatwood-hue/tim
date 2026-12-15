"""Deterministic voice routing, WAV lead-in, and missing speech engines."""

import time
import wave
from io import BytesIO

from app.services.extensions.tts import LEAD_FRAMES, SAMPLE_RATE, render_speech
from app.services.extensions.voice_router import route


def test_router_is_fast_and_deterministic():
    started = time.perf_counter()
    for _ in range(50):
        route("explode the engine to 60%")
    assert (time.perf_counter() - started) / 50 < 0.1

    assert route("pull codes")["action"]["command"] == "pull_codes"
    assert route("snapshot and diagnose")["action"]["command"] == "snapshot"
    assert route("inject vacuum leak")["action"]["scenario"] == "vacuum_leak_p0171"
    assert route("clear fault")["action"]["command"] == "clear"
    assert route("open manual page 42")["action"]["page"] == 42
    assert route("next page")["action"]["action"] == "next"
    assert route("close manual")["action"]["action"] == "close"
    part = route("what's the torque spec on the cylinder head bolts?")
    assert part["intent_type"] == "part_spec"
    assert part["action"]["mesh"] == "cylinder_head"
    assert "scene" not in part["action"]
    # The removed 3D demo commands no longer reach a scene action.
    for removed in ("explode the engine to 60%", "reassemble", "x-ray mode", "isolate the alternator", "focus on the IACV"):
        assert route(removed)["intent_type"] in {"diagnostic", "unknown"}
        assert route(removed)["action"]["type"] != "scene_command"


def test_tts_is_48k_stereo_with_lead_in():
    wav_bytes = render_speech("Cylinder head bolt torque is 63 newton meters.")
    with wave.open(BytesIO(wav_bytes), "rb") as handle:
        assert handle.getnchannels() == 2
        assert handle.getframerate() == SAMPLE_RATE
        assert handle.getsampwidth() == 2
        lead = handle.readframes(LEAD_FRAMES)
    assert lead == b"\x00" * len(lead)
    assert len(lead) == LEAD_FRAMES * 2 * 2


def test_transcribe_and_host_degrade_cleanly(client):
    device_id = client.post("/api/devices", json={"name": "Voice", "kind": "vehicle"}).json()["id"]
    wav = render_speech("pull codes")
    heard = client.post(
        f"/api/devices/{device_id}/voice/transcribe",
        files={"file": ("clip.wav", wav, "audio/wav")},
    )
    assert heard.status_code == 200
    body = heard.json()
    assert "degraded" in body
    if body["degraded"]:
        assert body["transcript"] == ""
        assert body["detail"]
    host = client.post("/api/voice/host", json={"enabled": True, "device_id": device_id})
    assert host.status_code == 200
    status = host.json()
    assert "mode" in status
    if status.get("degraded"):
        assert status["mode"] == "ptt"
    else:
        client.post("/api/voice/host", json={"enabled": False, "device_id": device_id})


def test_voice_inject_does_not_replace_an_adapter_session(client):
    device_id = client.post("/api/devices", json={"name": "Voice", "kind": "vehicle"}).json()["id"]
    started = client.post(
        f"/api/devices/{device_id}/telemetry/start",
        json={"mode": "serial", "scenario": "healthy_idle"},
    )
    assert started.status_code == 200
    assert started.json()["source_mode"] == "serial"

    blocked = client.post(f"/api/devices/{device_id}/voice/command", json={"text": "inject vacuum leak"})
    assert blocked.status_code == 200
    assert "adapter" in blocked.json()["response_text"].lower()
    state = client.get(f"/api/devices/{device_id}/telemetry/state").json()
    assert state["source_mode"] == "serial"
    sessions = client.get(f"/api/devices/{device_id}/telemetry/sessions").json()
    assert len(sessions) == 1
    assert sessions[0]["source_mode"] == "serial"

    client.post(f"/api/devices/{device_id}/telemetry/stop")
    allowed = client.post(f"/api/devices/{device_id}/voice/command", json={"text": "inject vacuum leak"})
    assert allowed.status_code == 200
    assert "test mode" in allowed.json()["response_text"].lower()
    state = client.get(f"/api/devices/{device_id}/telemetry/state").json()
    assert state["source_mode"] == "simulator"
    client.post(f"/api/devices/{device_id}/telemetry/stop")


def test_part_question_answers_with_verified_spec(client):
    from scripts.seed_demo import seed_demo

    info = seed_demo()
    device_id = info["device_id"]
    response = client.post(
        f"/api/devices/{device_id}/voice/command",
        json={"text": "what's the torque spec on the cylinder head bolts?"},
    )
    assert response.status_code == 200
    body = response.json()
    assert "63" in body["response_text"]
    assert "Nm" in body["response_text"]
    assert body["action"]["manual"]["page"] == 42
    audio = client.get(body["audio_url"])
    assert audio.status_code == 200
    assert audio.content[:4] == b"RIFF"
