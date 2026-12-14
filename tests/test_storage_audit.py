"""Storage, recording and replay audit regressions.

Each test below failed before the fix in this file's change set, or guards a
behaviour the audits depend on: gap markers must not become fake signals, an
open gap must not vanish on stop, normal 1 Hz spacing is not a gap, replay
never opens an adapter, and imports keep VINs redacted.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app import db
from app.services import capture_import
from app.services.extensions import obd
from app.services.extensions.obd import ReplayController, _replay_loop, recorder

CAPTURE = {
    "format": "tim-honda-capture/1",
    "kind": "drive",
    "vehicle": {"vin": "JHLRD2840WC123456", "year": 1998, "make": "Honda", "model": "CR-V"},
    "provider": {"id": "fixture", "version": "0.8.3", "source": "honda-enhanced"},
    "modules": [],
    "samples": [
        {"t": 0.0, "rpm": 800, "load_pct": 20, "signals": {"coolant_temp_c": 88}},
        {"t": 1.0, "rpm": 900, "load_pct": 22, "signals": {"coolant_temp_c": 89}},
        {"t": 2.0, "rpm": 1000, "load_pct": 24, "signals": {"coolant_temp_c": 90}},
    ],
}


@pytest.fixture(autouse=True)
def clean(client):
    db.reset_db()
    recorder.stop()
    yield


def make_session(device_id: int) -> int:
    return db.create_session(device_id, "recording", {"notes": "audit"}, "audit")


def test_replay_does_not_publish_the_gap_marker_as_a_signal(client):
    device_id = client.post("/api/devices", json={"name": "Replay car"}).json()["id"]
    session_id = make_session(device_id)
    db.add_telemetry_samples(
        session_id,
        [
            (100.0, "rpm", 800.0),
            (100.0, "load_pct", 20.0),
            (101.0, "__gap__", None),
            (104.0, "rpm", 1500.0),
            (104.0, "load_pct", 40.0),
        ],
    )

    published: list[dict] = []

    class FakeBus:
        async def publish(self, room, payload):
            published.append(payload)

        def set_state(self, *args, **kwargs):
            return None

        async def publish_state(self, *args, **kwargs):
            return None

    original = obd.bus
    obd.bus = FakeBus()
    try:
        controller = ReplayController()
        controller.device_id = device_id
        controller.session_id = session_id
        controller.speed = 20.0
        controller.active = True
        asyncio.run(_replay_loop(controller))
    finally:
        obd.bus = original

    ticks = [item for item in published if item.get("type") == "telemetry_tick"]
    assert ticks, "the replay must publish the recorded samples"
    for tick in ticks:
        assert "__gap__" not in tick["pids"], "the gap marker became a fake signal"
        assert all(value is not None for value in tick["pids"].values())
    gaps = [item for item in published if item.get("type") == "replay_gap"]
    assert gaps, "a disconnect gap must be published as a gap, not as a sample"
    assert gaps[0]["captured_at"].startswith("1970-01-01T00:01:41")


def test_replay_never_creates_an_adapter_session(client):
    device_id = client.post("/api/devices", json={"name": "No adapter"}).json()["id"]
    session_id = make_session(device_id)
    db.add_telemetry_samples(session_id, [(1.0, "rpm", 800.0), (1.0, "load_pct", 20.0)])
    assert obd.manager.get(device_id) is None
    response = client.post(
        f"/api/devices/{device_id}/telemetry/replay", json={"session_id": session_id, "speed_multiplier": 20.0}
    )
    assert response.status_code == 200, response.text
    client.post(f"/api/devices/{device_id}/telemetry/replay/stop", json={"action": "stop"})
    assert obd.manager.get(device_id) is None


def test_stop_closes_an_open_gap(client):
    device_id = client.post("/api/devices", json={"name": "Gap stop"}).json()["id"]
    client.post(f"/api/devices/{device_id}/telemetry/start", json={"mode": "simulator"})
    client.post(f"/api/devices/{device_id}/telemetry/record/start", json={"notes": "gap"})
    recorder.mark_gap(device_id)
    payload = recorder.stop()
    client.post(f"/api/devices/{device_id}/telemetry/stop")
    assert payload["gaps"], "an open gap was dropped when the recording stopped"
    assert payload["gaps"][0]["seconds"] >= 0


def test_regular_sample_spacing_is_not_a_gap(client):
    device_id = client.post("/api/devices", json={"name": "Steady"}).json()["id"]
    row = db.add_capture(device_id, "drive", "steady.json", capture_import.parse(json.dumps(CAPTURE).encode()), 3)
    detail = capture_import.detail(row["id"])
    assert detail["gaps"] == [], "normal 1 s spacing was reported as a time gap"

    jump = json.loads(json.dumps(CAPTURE))
    jump["samples"].append({"t": 30.0, "rpm": 2000, "load_pct": 50, "signals": {}})
    row = db.add_capture(device_id, "drive", "jump.json", capture_import.parse(json.dumps(jump).encode()), 4)
    gaps = capture_import.detail(row["id"])["gaps"]
    assert any(gap[0] == 2.0 and gap[1] == 30.0 for gap in gaps)


def test_malformed_and_write_captures_are_refused():
    with pytest.raises(ValueError):
        capture_import.parse(b"not json")
    broken = dict(CAPTURE)
    broken["samples"] = list(reversed(CAPTURE["samples"]))
    with pytest.raises(ValueError):
        capture_import.parse(json.dumps(broken).encode())
    write = dict(CAPTURE)
    write["events"] = [{"op": "clear_dtcs"}]
    with pytest.raises(ValueError):
        capture_import.parse(json.dumps(write).encode())


def test_export_redacts_the_vin_and_keeps_the_stored_capture(client):
    device_id = client.post("/api/devices", json={"name": "VIN car"}).json()["id"]
    row = db.add_capture(device_id, "drive", "vin.json", capture_import.parse(json.dumps(CAPTURE).encode()), 3)
    exported = capture_import.export(row["id"])["document"]
    assert exported["vehicle"]["vin"] == "VIN redacted"
    stored = db.get_capture(row["id"])
    assert stored["payload"]["vehicle"]["vin"] != "JHLRD2840WC123456"
    assert stored["payload"]["vehicle"]["vin_redacted"] is True


def test_migrations_are_idempotent(client):
    db.init_db()
    db.init_db()
    columns = [row["name"] for row in db._rows("PRAGMA table_info(devices)")]
    assert columns.count("nickname") == 1
    assert columns.count("fuel_type") == 1
    tables = {row["name"] for row in db._rows("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"captures", "module_scans", "tune_maps", "tune_revisions"} <= tables
