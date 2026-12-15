"""Telemetry recording, replay at 0.5x/1x/2x, scrubbing, and freeze frames."""

from __future__ import annotations

import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app import db
from app.routers import recording
from app.services import diagnostic_service
from app.services.extensions.obd import manager
from app.services.extensions.obd_simulator import ReplaySource


def _device(client, name: str = "Recorder car") -> int:
    response = client.post("/api/devices", json={"name": name, "kind": "vehicle"})
    assert response.status_code == 200
    return response.json()["id"]


class StartIn(BaseModel):
    mode: str = "simulator"
    scenario: str = "healthy_idle"


def _mini_client() -> TestClient:
    """Recording router plus test-only telemetry helpers on one event loop."""
    mini = FastAPI()
    mini.include_router(recording.router)

    @mini.post("/_test/devices/{device_id}/telemetry/start")
    async def _start(device_id: int, body: StartIn):
        session = await manager.start(device_id, mode=body.mode, scenario=body.scenario)
        return session.state()

    @mini.post("/_test/devices/{device_id}/telemetry/stop")
    async def _stop(device_id: int):
        await manager.stop(device_id)
        return {"running": False}

    @mini.get("/_test/devices/{device_id}/telemetry/state")
    def _state(device_id: int):
        session = manager.get(device_id)
        return session.state() if session else {"running": False, "latest": None}

    return TestClient(mini)


def test_replay_source_speeds_and_seek():
    samples = [
        {"t": 0.0, "pids": {"rpm": 800.0}, "dtcs": []},
        {"t": 1.0, "pids": {"rpm": 900.0}, "dtcs": ["P0171"]},
        {"t": 2.0, "pids": {"rpm": 1000.0}, "dtcs": ["P0171"]},
    ]
    fast = ReplaySource(recording_id=None, speed=2.0, hz=10.0, samples=samples)
    assert fast.duration == 2.0
    assert fast.tick()["pids"]["rpm"] == 800.0
    assert abs(fast.t - 0.2) < 1e-9
    for _ in range(4):
        fast.tick()
    # t is now 1.0: the sample at 1.0 applies.
    assert abs(fast.t - 1.0) < 1e-9
    assert fast.tick()["pids"]["rpm"] == 900.0
    assert fast.tick()["dtcs"] == ["P0171"]

    half = ReplaySource(recording_id=None, speed=0.5, hz=10.0, samples=samples)
    half.tick()
    assert abs(half.t - 0.05) < 1e-9
    half.seek(1.5)
    assert half.tick()["pids"]["rpm"] == 900.0
    half.seek(2.0)
    assert half.tick()["pids"]["rpm"] == 1000.0

    scrubbed = ReplaySource(recording_id=None, speed=1.0, start_s=1.0, hz=1.0, samples=samples)
    assert scrubbed.tick()["pids"]["rpm"] == 900.0
    assert scrubbed.tick()["pids"]["rpm"] == 1000.0
    # Loops back to the start time after the end.
    assert scrubbed.tick()["pids"]["rpm"] == 900.0

    cleared = ReplaySource(recording_id=None, speed=1.0, hz=1.0, samples=samples)
    cleared.clear_faults()
    assert cleared.tick()["pids"]["rpm"] == 800.0
    cleared.seek(1.0)
    assert cleared.tick()["dtcs"] == []

    clamped = ReplaySource(recording_id=None, speed=1.0, start_s=99.0, hz=1.0, samples=samples)
    assert clamped.tick()["pids"]["rpm"] == 1000.0

    try:
        ReplaySource(recording_id=None, samples=[])
    except ValueError:
        pass
    else:
        raise AssertionError("an empty recording must be rejected")
    try:
        ReplaySource(recording_id=None, speed=0, samples=samples)
    except ValueError:
        pass
    else:
        raise AssertionError("speed 0 must be rejected")


def test_record_stop_list_and_samples(client):
    device_id = _device(client)
    with _mini_client() as mini:
        early = mini.post(f"/api/devices/{device_id}/telemetry/record/start")
        assert early.status_code == 409

        started_telemetry = mini.post(
            f"/_test/devices/{device_id}/telemetry/start",
            json={"mode": "simulator", "scenario": "vacuum_leak_p0171"},
        )
        assert started_telemetry.status_code == 200
        started = mini.post(f"/api/devices/{device_id}/telemetry/record/start")
        assert started.status_code == 200, started.text
        recording_id = started.json()["recording_id"]
        assert started.json()["ok"] is True
        assert started.json()["started_at"]

        again = mini.post(f"/api/devices/{device_id}/telemetry/record/start")
        assert again.status_code == 409

        time.sleep(0.7)
        state = mini.get(f"/_test/devices/{device_id}/telemetry/state").json()
        assert state["recording"]["recording_id"] == recording_id

        stopped = mini.post(f"/api/devices/{device_id}/telemetry/record/stop")
        assert stopped.status_code == 200, stopped.text
        body = stopped.json()
        assert body["recording_id"] == recording_id
        assert body["sample_count"] >= 3
        assert body["duration_s"] > 0

        assert mini.post(f"/api/devices/{device_id}/telemetry/record/stop").status_code == 409

        listed = mini.get(f"/api/devices/{device_id}/telemetry/recordings").json()["recordings"]
        assert len(listed) == 1
        assert listed[0]["id"] == recording_id
        assert listed[0]["sample_count"] == body["sample_count"]
        assert listed[0]["ended_at"]
        assert listed[0]["source_mode"] == "simulator"

        samples_response = mini.get(f"/api/recordings/{recording_id}/samples")
        assert samples_response.status_code == 200
        payload = samples_response.json()
        assert payload["recording_id"] == recording_id
        rows = payload["samples"]
        assert len(rows) == body["sample_count"]
        assert rows[0]["pids"]["rpm"] is not None
        assert "P0171" in rows[-1]["dtcs"]
        assert rows[0]["t"] <= rows[-1]["t"]

        thinned = mini.get(f"/api/recordings/{recording_id}/samples?limit=1").json()["samples"]
        assert len(thinned) == 1
        window = mini.get(
            f"/api/recordings/{recording_id}/samples?start_s={rows[-1]['t']}"
        ).json()["samples"]
        assert window
        assert all(item["t"] >= rows[-1]["t"] for item in window)
        assert mini.get("/api/recordings/999999/samples").status_code == 404

        # Stopping the session finalizes a recording that is still running.
        mini.post(f"/_test/devices/{device_id}/telemetry/stop")
        mini.post(
            f"/_test/devices/{device_id}/telemetry/start",
            json={"mode": "simulator", "scenario": "healthy_idle"},
        )
        second_id = mini.post(f"/api/devices/{device_id}/telemetry/record/start").json()["recording_id"]
        time.sleep(0.35)
        mini.post(f"/_test/devices/{device_id}/telemetry/stop")
        listed = mini.get(f"/api/devices/{device_id}/telemetry/recordings").json()["recordings"]
        assert len(listed) == 2
        assert listed[0]["id"] == second_id
        assert listed[0]["ended_at"]
        assert listed[0]["sample_count"] >= 1


def test_replay_speed_and_scrub_through_session(client):
    device_id = _device(client)
    with _mini_client() as mini:
        mini.post(
            f"/_test/devices/{device_id}/telemetry/start",
            json={"mode": "simulator", "scenario": "vacuum_leak_p0171"},
        )
        mini.post(f"/api/devices/{device_id}/telemetry/record/start")
        time.sleep(0.7)
        recording_id = mini.post(f"/api/devices/{device_id}/telemetry/record/stop").json()["recording_id"]
        samples = mini.get(f"/api/recordings/{recording_id}/samples").json()["samples"]
        assert len(samples) >= 4
        index = min(3, len(samples) - 1)
        target = samples[index]

        played = mini.post(
            f"/api/devices/{device_id}/telemetry/replay",
            json={"recording_id": recording_id, "speed": 2.0, "start_s": target["t"]},
        )
        assert played.status_code == 200, played.text
        assert played.json()["ok"] is True
        state = mini.get(f"/_test/devices/{device_id}/telemetry/state").json()
        assert state["source_mode"] == "replay"
        assert state["connected"] is True
        assert state["replay"]["recording_id"] == recording_id
        assert state["replay"]["speed"] == 2.0
        nearby = {
            samples[i]["pids"]["rpm"]
            for i in range(max(0, index - 1), min(len(samples), index + 2))
        }
        assert state["latest"]["pids"]["rpm"] in nearby
        time.sleep(0.35)
        advanced = mini.get(f"/_test/devices/{device_id}/telemetry/state").json()
        assert advanced["replay"]["t"] > target["t"]
        assert advanced["latest"]["source_mode"] == "replay"

        half = mini.post(
            f"/api/devices/{device_id}/telemetry/replay",
            json={"recording_id": recording_id, "speed": 0.5, "start_s": target["t"]},
        )
        assert half.status_code == 200, half.text
        state = mini.get(f"/_test/devices/{device_id}/telemetry/state").json()
        assert state["replay"]["speed"] == 0.5
        assert state["latest"]["pids"]["rpm"] in nearby

        bad_speed = mini.post(
            f"/api/devices/{device_id}/telemetry/replay",
            json={"recording_id": recording_id, "speed": 0},
        )
        assert bad_speed.status_code == 400
        bad_start = mini.post(
            f"/api/devices/{device_id}/telemetry/replay",
            json={"recording_id": recording_id, "speed": 1.0, "start_s": -1},
        )
        assert bad_start.status_code == 400
        missing = mini.post(
            f"/api/devices/{device_id}/telemetry/replay",
            json={"recording_id": 999999, "speed": 1.0},
        )
        assert missing.status_code == 404
        other_id = _device(client, "Other car")
        wrong_device = mini.post(
            f"/api/devices/{other_id}/telemetry/replay",
            json={"recording_id": recording_id, "speed": 1.0},
        )
        assert wrong_device.status_code == 404
        assert mini.post("/api/devices/999999/telemetry/replay", json={"recording_id": recording_id}).status_code == 404

        mini.post(f"/_test/devices/{device_id}/telemetry/stop")
        after = mini.get(f"/_test/devices/{device_id}/telemetry/state").json()
        assert after["running"] is False


def test_deleting_device_removes_recordings(client):
    device_id = _device(client)
    with _mini_client() as mini:
        mini.post(
            f"/_test/devices/{device_id}/telemetry/start",
            json={"mode": "simulator", "scenario": "healthy_idle"},
        )
        mini.post(f"/api/devices/{device_id}/telemetry/record/start")
        time.sleep(0.3)
        recording_id = mini.post(f"/api/devices/{device_id}/telemetry/record/stop").json()["recording_id"]
        assert db._rows("SELECT id FROM telemetry_recordings WHERE device_id = ?", (device_id,))
        assert db._rows("SELECT id FROM telemetry_recording_samples WHERE recording_id = ?", (recording_id,))
        mini.post(f"/_test/devices/{device_id}/telemetry/stop")
        assert client.delete(f"/api/devices/{device_id}").status_code == 200
        assert db._rows("SELECT id FROM telemetry_recordings WHERE device_id = ?", (device_id,)) == []
        assert db._rows("SELECT id FROM telemetry_recording_samples WHERE recording_id = ?", (recording_id,)) == []
        assert mini.get(f"/api/recordings/{recording_id}/samples").status_code == 404


def test_freeze_frame_keeps_the_moment_the_code_appeared(client):
    device_id = _device(client)
    with _mini_client() as mini:
        mini.post(
            f"/_test/devices/{device_id}/telemetry/start",
            json={"mode": "simulator", "scenario": "misfire_cyl3_p0303"},
        )
        time.sleep(0.4)
        state = mini.get(f"/_test/devices/{device_id}/telemetry/state").json()
        frames = state["latest"].get("freeze_frames") or {}
        assert "P0303" in frames
        assert frames["P0303"]["pids"]["rpm"] is not None
        assert frames["P0303"]["t"]
        mini.post(f"/_test/devices/{device_id}/telemetry/stop")

    sample = {"pids": {"rpm": 700.0, "stft_b1": 3.0}, "dtcs": ["P0303"], "captured_at": "t0"}
    later = {"pids": {"rpm": 850.0, "stft_b1": 9.0}, "dtcs": ["P0303"], "captured_at": "t1"}
    extracted = diagnostic_service.extract_freeze_frames([sample, later], ["P0303"])
    assert extracted["P0303"]["pids"]["rpm"] == 700.0
    assert extracted["P0303"]["t"] == "t0"
    flat = diagnostic_service.extract_freeze_frames([later], ["P0171"])
    assert flat["P0171"]["pids"]["rpm"] == 850.0
    prompt = diagnostic_service.build_llm_prompt(
        {"id": 1, "name": "Car"},
        None,
        [sample, later],
        ["P0303"],
        [],
        diagnostic_service.analyze([sample, later], ["P0303"]),
    )
    assert "Freeze frame: P0303" in prompt
    assert "rpm=700.0" in prompt
