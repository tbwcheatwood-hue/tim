"""Deterministic voice routing, WAV lead-in, barge-in, and tree navigation."""

import subprocess
import time
import wave
from io import BytesIO

from app import db
from app.services.extensions import tts
from app.services.extensions.tts import LEAD_FRAMES, SAMPLE_RATE, render_speech
from app.services.extensions.voice_router import route
from app.services.garage_bus import bus


def test_router_is_fast_and_deterministic():
    started = time.perf_counter()
    for _ in range(50):
        route("explode the engine to 60%")
    assert (time.perf_counter() - started) / 50 < 0.1

    assert route("explode the engine to 60%")["action"]["explode"] == 0.6
    assert route("reassemble")["action"]["explode"] == 0
    assert route("x-ray mode")["action"]["view"] == "xray"
    assert route("isolate the alternator")["action"]["isolate"] == "alternator"
    assert route("focus on the IACV")["action"]["focus"] == "iacv"
    torque = route("show head bolt torque sequence")
    assert torque["action"]["torque_sequence"] is True
    assert torque["action"]["focus"] == "cylinder_head"
    assert route("pull codes")["action"]["command"] == "pull_codes"
    assert route("snapshot and diagnose")["action"]["command"] == "snapshot"
    assert route("inject vacuum leak")["action"]["scenario"] == "vacuum_leak_p0171"
    assert route("clear fault")["action"]["command"] == "clear"
    assert route("open manual page 42")["action"]["page"] == 42
    assert route("next page")["action"]["action"] == "next"
    assert route("close manual")["action"]["action"] == "close"
    part = route("what's the torque spec on the cylinder head bolts?")
    assert part["intent_type"] == "part_spec"
    assert part["action"]["scene"]["focus"] == "cylinder_head"
    assert part["action"]["scene"]["torque_sequence"] is True
    assert part["action"]["lab3d"]["command"] == "focus"
    assert part["action"]["lab3d"]["part_id"] == "cylinder_head"


def test_router_navigates_trees_and_the_lab():
    assert route("next step")["intent_type"] == "diagnostic_tree"
    assert route("next step")["action"] == {"type": "tree", "command": "next"}
    assert route("previous step")["action"]["command"] == "prev"
    assert route("mark passed")["action"]["command"] == "pass"
    assert route("mark it failed")["action"]["command"] == "fail"
    assert route("start over the tree")["action"]["command"] == "restart"
    repeat = route("repeat torque spec")
    assert repeat["intent_type"] == "diagnostic_tree"
    assert repeat["action"] == {"type": "tree_repeat", "command": "repeat"}
    assert route("say that again")["action"]["type"] == "tree_repeat"

    explode = route("explode view")
    assert explode["intent_type"] == "lab3d"
    assert explode["action"]["type"] == "lab3d"
    assert explode["action"]["command"] == "explode"
    assert explode["action"]["explode"] == 0.65
    reset = route("reset view")
    assert reset["intent_type"] == "lab3d"
    assert reset["action"]["command"] == "reset"

    assert route("start recording")["action"]["command"] == "record_start"
    assert route("stop recording")["action"]["command"] == "record_stop"


def test_tts_is_48k_stereo_with_lead_in():
    wav_bytes = render_speech("Cylinder head bolt torque is 63 newton meters.")
    with wave.open(BytesIO(wav_bytes), "rb") as handle:
        assert handle.getnchannels() == 2
        assert handle.getframerate() == SAMPLE_RATE
        assert handle.getsampwidth() == 2
        lead = handle.readframes(LEAD_FRAMES)
    assert lead == b"\x00" * len(lead)
    assert len(lead) == LEAD_FRAMES * 2 * 2


def test_barge_in_stops_a_tracked_player_within_100ms():
    installed = tts.install_barge_in()
    assert installed["installed"] is True
    assert installed["listener"] == "vad_speech_start"
    assert bus.listeners.count(tts._barge_in_listener) == 1
    assert tts.install_barge_in()["installed"] is True
    assert bus.listeners.count(tts._barge_in_listener) == 1
    assert tts.stop_immediately()["stopped"] is False

    process = subprocess.Popen(["sleep", "30"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with tts._playback_lock:
            tts._playback.update({"proc": process, "pid": process.pid, "path": None})
        assert tts.is_speaking() is True
        started = time.perf_counter()
        tts._barge_in_listener(1, {"type": "vad_speech_start"})
        elapsed = time.perf_counter() - started
        process.wait(timeout=2)
        assert elapsed < 0.1
        assert tts.is_speaking() is False
        assert process.poll() is not None
    finally:
        if process.poll() is None:
            process.kill()
        with tts._playback_lock:
            tts._playback.update({"proc": None, "pid": None, "path": None})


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
    assert status["mode"] in {"ptt", "wake"}
    assert "wake_phrase" in status
    assert "noise_floor_dbfs" in status
    if status.get("degraded"):
        assert status["mode"] == "ptt"
    else:
        client.post("/api/voice/host", json={"enabled": False, "device_id": device_id})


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


def test_voice_navigates_the_diagnostic_tree(client):
    db.set_setting("tts_engine", "synth")
    device_id = client.post("/api/devices", json={"name": "Tree", "kind": "vehicle"}).json()["id"]
    client.post(f"/api/devices/{device_id}/telemetry/start", json={"mode": "simulator", "scenario": "vacuum_leak"})
    opened = client.post(f"/api/devices/{device_id}/diagnostic/tree", json={"code": "P0171"})
    assert opened.status_code == 200
    first = opened.json()
    assert first["index"] == 1
    assert first["step_index"] == 0
    assert first["step"]["step_id"]

    advanced = client.post(f"/api/devices/{device_id}/voice/command", json={"text": "next step"})
    assert advanced.status_code == 200
    assert advanced.json()["intent_type"] == "diagnostic_tree"
    assert advanced.json()["response_text"]
    after = client.get(f"/api/devices/{device_id}/diagnostic/tree").json()
    assert after["index"] == 2

    passed = client.post(f"/api/devices/{device_id}/voice/command", json={"text": "mark passed"})
    assert passed.status_code == 200
    assert passed.json()["action"]["type"] == "tree"

    repeat = client.post(f"/api/devices/{device_id}/voice/command", json={"text": "repeat torque spec"})
    assert repeat.status_code == 200
    assert "torque" in repeat.json()["response_text"].lower()

    lab = client.post(f"/api/devices/{device_id}/voice/command", json={"text": "explode view"})
    assert lab.status_code == 200
    assert lab.json()["intent_type"] == "lab3d"


def test_voice_recording_commands_toggle_the_recorder(client):
    db.set_setting("tts_engine", "synth")
    device_id = client.post("/api/devices", json={"name": "Rec", "kind": "vehicle"}).json()["id"]
    started = client.post(f"/api/devices/{device_id}/voice/command", json={"text": "start recording"})
    assert started.status_code == 200
    assert started.json()["action"]["command"] == "record_start"
    assert client.get(f"/api/devices/{device_id}/telemetry/record/status").json()["recording"] is True
    stopped = client.post(f"/api/devices/{device_id}/voice/command", json={"text": "stop recording"})
    assert stopped.status_code == 200
    assert stopped.json()["action"]["command"] == "record_stop"
    assert client.get(f"/api/devices/{device_id}/telemetry/record/status").json()["recording"] is False


def test_vad_calibrates_to_a_noisy_floor():
    from app.services.extensions.voice import VAD, dbfs, rms_dbfs

    assert dbfs([0] * 32) == -120.0
    assert dbfs([32767] * 32) > -0.1
    assert dbfs([328] * 32) > -50
    assert rms_dbfs(b"\x00\x00" * 16) == -120.0

    vad = VAD(floor_dbfs=-42.0, hangover_ms=600, sample_rate=16000)
    ambient = [-46.0 + (index % 3) * 0.4 for index in range(200)]
    vad.calibrate(ambient, seconds=2.0)
    assert -60.0 <= vad.floor_dbfs <= -20.0
    assert vad.floor_dbfs > -46.0

    quiet = vad.state(vad.floor_dbfs - 6.0)
    assert quiet["speech"] is False
    loud = vad.state(vad.floor_dbfs + 12.0)
    assert loud["speech"] is True
    assert vad.state(vad.floor_dbfs - 6.0)["hangover_active"] is True


def test_headless_audio_degrades_without_devices(monkeypatch):
    from app.services.extensions import voice

    # No host player installed: play() reports it, never raises and never speaks.
    monkeypatch.setattr(tts.shutil, "which", lambda name: None)
    played = tts.play(text="checking the charging system")
    assert played["playing"] is False
    assert played["player"] is None
    assert played["detail"]
    assert tts.play()["playing"] is False
    assert tts.is_speaking() is False
    assert tts.stop_immediately()["stopped"] in {True, False}
    assert tts._barge_in_listener(1, {"type": "vad_speech_start"}) is None
    assert tts._barge_in_listener(1, None) is None

    # No microphone stack (CI, headless server): the listener reports degraded.
    monkeypatch.setattr(voice, "importable", lambda name: False)
    status = voice.start_host_listener(1)
    assert status["mode"] in {"ptt", "wake"}
    assert status["degraded"] is True
    assert status["running"] is False
    assert status["detail"]
    assert voice.stop_host_listener()["running"] is False


def test_router_accepts_empty_and_odd_transcripts():
    for text in ["", "   ", "?!...", "x" * 300, "NEXT STEP", "next   step!!", None, 42]:
        decision = route(text)
        assert decision["intent_type"]
        assert isinstance(decision["action"], dict)
        assert decision["action"].get("type")
    assert route(None)["intent_type"] == "unknown"
    assert route("NEXT STEP")["action"] == {"type": "tree", "command": "next"}
    assert route("Explode The Engine To 60%!")["action"]["explode"] == 0.6
