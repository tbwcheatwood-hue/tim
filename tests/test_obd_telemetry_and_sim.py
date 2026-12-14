"""Ring buffer, driveway + HIL scenarios, recording, replay, and diagnosis."""

import asyncio

import pytest

from app import db
from app.services import runtime
from app.services.diagnostic_service import evaluate_anomalies
from app.services.extensions.obd import (
    RingBuffer,
    decode_dtc_bytes,
    decode_pid_value,
    manager,
    replay_control,
    replay_session,
    replay_status,
    start_recording,
    stop_recording,
    wait_for_replay,
)
from app.services.extensions.obd_simulator import SCENARIOS, sample_scenario
from app.services.garage_bus import bus

ORIGINAL_SCENARIOS = {
    "healthy_idle",
    "vacuum_leak_p0171",
    "misfire_cyl3_p0303",
    "overheating_thermostat_p0128",
    "lazy_o2_sensor_p0133",
}
HIL_SCENARIOS = {
    "normal",
    "vacuum_leak",
    "o2_sensor_dead",
    "coolant_overheat",
    "random_misfire",
    "adapter_drop",
    "low_battery",
}


def _fresh() -> None:
    db.reset_db()
    manager.reset()


def _listener(sink: list):
    def listen(device_id, message):
        sink.append(message)

    return listen


def test_ring_buffer_keeps_five_minutes():
    ring = RingBuffer(hz=8, seconds=300)
    assert ring.maxlen == 2400
    for index in range(ring.maxlen + 25):
        ring.append({"i": index})
    assert len(ring) == ring.maxlen
    assert ring.snapshot()[0]["i"] == 25
    assert ring.snapshot()[-1]["i"] == ring.maxlen + 24


def test_pid_and_dtc_decoders():
    key, rpm = decode_pid_value("0C", bytes([0x0C, 0x80]))
    assert key == "rpm"
    assert rpm == 800
    assert decode_dtc_bytes(bytes([0x01, 0x71, 0x00, 0x00])) == ["P0171"]


def test_fault_scenarios():
    assert ORIGINAL_SCENARIOS | HIL_SCENARIOS == set(SCENARIOS)
    assert ORIGINAL_SCENARIOS <= set(SCENARIOS)

    trims = []
    oxygen = []
    for index in range(40):
        sample = sample_scenario("healthy_idle", index * 0.05, load=0.05)
        assert sample["dtcs"] == []
        trims.append(abs(sample["pids"]["stft_b1"]))
        trims.append(abs(sample["pids"]["ltft_b1"]))
        oxygen.append(sample["pids"]["o2_b1s1_v"])
    assert max(trims) < 3
    assert min(oxygen) < 0.25 and max(oxygen) > 0.75

    idle = sample_scenario("vacuum_leak_p0171", 1.0, load=0.05)
    loaded = sample_scenario("vacuum_leak_p0171", 1.0, load=0.8)
    assert idle["dtcs"] == ["P0171"]
    assert 16 <= idle["pids"]["stft_b1"] <= 22
    assert 16 <= idle["pids"]["ltft_b1"] <= 22
    assert loaded["pids"]["stft_b1"] < idle["pids"]["stft_b1"] - 8

    misfire = [sample_scenario("misfire_cyl3_p0303", index * 0.02, load=0.05) for index in range(100)]
    rpms = [sample["pids"]["rpm"] for sample in misfire]
    assert misfire[0]["dtcs"] == ["P0303"]
    assert min(rpms) < (sum(rpms) / len(rpms) - 70)
    assert max(sample["pids"]["timing_advance_deg"] for sample in misfire) < 8

    cool_low = sample_scenario("overheating_thermostat_p0128", 20, load=0.1)
    cool_high = sample_scenario("overheating_thermostat_p0128", 20, load=0.9)
    assert cool_low["pids"]["coolant_temp_c"] > 108
    assert cool_high["pids"]["coolant_temp_c"] > cool_low["pids"]["coolant_temp_c"]
    assert "P0128" in cool_low["dtcs"]

    lazy = [sample_scenario("lazy_o2_sensor_p0133", index * 0.1, load=0.2)["pids"]["o2_b1s1_v"] for index in range(80)]
    assert "P0133" in sample_scenario("lazy_o2_sensor_p0133", 1, load=0.2)["dtcs"]
    assert max(lazy) - min(lazy) < 0.45
    assert min(lazy) > 0.2 and max(lazy) < 0.8


def test_hil_scenarios_match_their_brief():
    """normal, vacuum_leak, o2_sensor_dead, coolant_overheat, random_misfire."""
    for index in range(12):
        calm = sample_scenario("normal", index * 0.4)
        assert calm["dtcs"] == []
        assert abs(calm["pids"]["stft_b1"]) < 3
        assert abs(calm["pids"]["ltft_b1"]) < 3
        assert calm["pids"]["misfire_count"] == 0

    leak = sample_scenario("vacuum_leak", 0.3, load=0.05)
    assert leak["dtcs"] == ["P0171"]
    assert 16.0 <= leak["pids"]["stft_b1"] <= 20.0
    assert 13.0 <= leak["pids"]["ltft_b1"] <= 15.5
    assert abs(leak["pids"]["stft_b1"]) > 10

    dead = [sample_scenario("o2_sensor_dead", index * 0.25, load=0.3) for index in range(8)]
    assert all(sample["dtcs"] == ["P0134"] for sample in dead)
    assert {sample["pids"]["o2_b1s1_v"] for sample in dead} == {0.45}

    hot = sample_scenario("coolant_overheat", 16.0, load=0.6)
    assert hot["pids"]["coolant_temp_c"] > 112
    assert "P0217" in hot["dtcs"]
    assert sample_scenario("coolant_overheat", 0.0, load=0.1)["pids"]["coolant_temp_c"] < 100

    early = sample_scenario("random_misfire", 0.5, load=0.2)
    late = sample_scenario("random_misfire", 9.0, load=0.2)
    assert early["dtcs"] == ["P0300"]
    assert late["pids"]["misfire_count"] > early["pids"]["misfire_count"]
    jitter = [sample_scenario("random_misfire", 1.0 + index * 0.03, load=0.2)["pids"]["rpm"] for index in range(40)]
    assert max(jitter) - min(jitter) > 100


def test_snapshot_persists_ranked_diagnosis(client):
    created = client.post(
        "/api/devices",
        json={"name": "CR-V", "kind": "vehicle", "year": 1998, "make": "Honda", "model": "CR-V", "engine_code": "B20B"},
    )
    device_id = created.json()["id"]
    started = client.post(
        f"/api/devices/{device_id}/telemetry/start",
        json={"mode": "simulator", "scenario": "vacuum_leak_p0171"},
    )
    assert started.status_code == 200
    snapshot = client.post(f"/api/devices/{device_id}/telemetry/snapshot")
    assert snapshot.status_code == 200
    body = snapshot.json()
    assert body["source"] in {"rules", "rules+llm"}
    assert body["root_causes"]
    assert body["root_causes"][0]["confidence"] >= 0.7
    assert "maf_sensor" in body["suspect_meshes"]
    tests = " ".join(body["root_causes"][0]["verification_tests"]).lower()
    assert "vacuum" in tests or "multimeter" in tests
    assert "P0171" in body["prompt"]
    assert "B20B" in body["prompt"]
    stored = client.get(f"/api/devices/{device_id}/telemetry/snapshots")
    row = stored.json()[0]
    assert row["ai_diagnosis_md"]
    assert len(row["pids_ring"]) >= 1
    assert "rpm" in row["pids_ring"][-1]["pids"]


def test_recording_writes_samples_and_dtc_freeze_frames():
    _fresh()

    async def scenario():
        runtime.set_loop(asyncio.get_running_loop())
        device_id = db.create_device("Bench", "vehicle")["id"]
        session = await manager.start(device_id, mode="simulator", scenario="vacuum_leak")
        started = start_recording(device_id, "bench pull")
        assert started["recording"] is True
        assert started["session_id"] == session.session_id
        for _ in range(30):
            await session.push_sample()
            await asyncio.sleep(0.005)
        stopped = stop_recording()
        assert stopped["recording"] is False
        await manager.stop(device_id)

        recordings = db.list_recordings(device_id)
        assert recordings, "recording must leave a session with samples"
        assert recordings[0]["sample_count"] > 0
        events = db.dtc_events_for_session(recordings[0]["id"])
        assert any(event["code"] == "P0171" and event["status"] == "active" for event in events)
        freeze = next(event["freeze_frame"] for event in events if event["code"] == "P0171")
        assert freeze["rpm"] > 0
        assert freeze["stft_b1"] > 10
        return device_id

    asyncio.run(scenario())


def test_replay_streams_recorded_samples_with_controls():
    _fresh()

    async def scenario():
        runtime.set_loop(asyncio.get_running_loop())
        device_id = db.create_device("Replay", "vehicle")["id"]
        session = await manager.start(device_id, mode="simulator", scenario="vacuum_leak")
        start_recording(device_id, "replay source")
        for _ in range(24):
            await session.push_sample()
            await asyncio.sleep(0.005)
        stop_recording()
        await manager.stop(device_id)
        recording_id = db.list_recordings(device_id)[0]["id"]

        seen: list = []
        listen = _listener(seen)
        bus.add_listener(listen)
        try:
            started = await replay_session(device_id, recording_id, 20.0)
            assert started["active"] is True
            assert started["session_id"] == recording_id
            finished = await wait_for_replay(device_id, 10.0)
        finally:
            bus.remove_listener(listen)

        assert finished["finished"] is True
        assert finished["ticks"] > 0
        ticks = [message for message in seen if message.get("replay") and message.get("type") == "telemetry_tick"]
        assert ticks
        assert ticks[0]["source_mode"] == "replay"
        assert 0.0 <= ticks[0]["position"] <= ticks[-1]["position"]
        assert ticks[0]["pids"]
        assert any(message.get("type") == "dtc_alert" for message in seen)

        await replay_session(device_id, recording_id, 20.0)
        paused = await replay_control(device_id, "pause")
        assert paused["paused"] is True
        resumed = await replay_control(device_id, "resume")
        assert resumed["paused"] is False
        sought = await replay_control(device_id, "seek", 0.0)
        assert sought["active"] is True
        stopped = await replay_control(device_id, "stop")
        assert stopped["active"] is False
        assert replay_status(device_id)["active"] is False

        try:
            await replay_session(device_id, 9999, 1.0)
        except ValueError:
            pass
        else:
            raise AssertionError("replay must reject an unknown session")

    asyncio.run(scenario())


def test_anomaly_detector_flags_each_threshold():
    healthy = [{"pids": {
        "stft_b1": 2.0, "ltft_b1": -3.0, "coolant_temp_c": 91.0,
        "battery_v": 14.1, "rpm": 780.0, "misfire_count": 0,
    }}]
    assert evaluate_anomalies(healthy) == []

    failing = [{"pids": {
        "stft_b1": 18.0, "ltft_b1": -12.0, "coolant_temp_c": 110.0,
        "battery_v": 11.9, "rpm": 820.0, "misfire_count": 4,
    }}]
    flagged = {item["id"]: item for item in evaluate_anomalies(failing)}
    assert set(flagged) == {"stft_high", "ltft_high", "coolant_hot", "voltage_low", "misfire_active"}
    assert flagged["coolant_hot"]["severity"] == "critical"
    assert flagged["misfire_active"]["severity"] == "critical"
    assert flagged["stft_high"]["value"] == 18.0

    cranking = [{"pids": {"battery_v": 11.4, "rpm": 0.0}}]
    assert evaluate_anomalies(cranking) == []


def test_zero_hz_and_missing_pid_values_are_safe():
    from app.services.extensions.obd_simulator import DrivewaySimulator

    assert DrivewaySimulator("healthy_idle", hz=0).hz == 8.0
    assert DrivewaySimulator("normal", hz=-4).hz == 8.0
    assert DrivewaySimulator("normal", hz="0").hz == 8.0
    tick = DrivewaySimulator("normal", hz=0).tick()
    assert tick["pids"]["rpm"] > 0
    assert RingBuffer(hz=0).maxlen == 1

    assert decode_pid_value("0C", b"") is None
    assert decode_pid_value("ZZ", bytes([1, 2])) is None
    key, value = decode_pid_value("0C", bytes([0x0C]))
    assert key == "rpm" and value > 0

    blank = {
        "pids": {
            name: None
            for name in ("stft_b1", "ltft_b1", "coolant_temp_c", "battery_v", "rpm", "misfire_count")
        }
    }
    assert evaluate_anomalies([blank]) == []
    assert evaluate_anomalies([{}, {"pids": {}}, {"pids": None}]) == []


def test_replay_owns_the_room_until_it_stops():
    _fresh()

    async def scenario():
        runtime.set_loop(asyncio.get_running_loop())
        device_id = db.create_device("Exclusive", "vehicle")["id"]
        session = await manager.start(device_id, mode="simulator", scenario="vacuum_leak")
        start_recording(device_id, "exclusive")
        for _ in range(20):
            await session.push_sample()
        stop_recording()
        await manager.stop(device_id)
        recording_id = db.list_recordings(device_id)[0]["id"]

        await replay_session(device_id, recording_id, 0.5)
        with pytest.raises(RuntimeError):
            await manager.set_scenario(device_id, "normal")
        with pytest.raises(RuntimeError):
            await manager.clear_faults(device_id)

        # Starting live polling ends the replay instead of interleaving with it.
        await manager.start(device_id, mode="simulator", scenario="normal")
        assert replay_status(device_id)["active"] is False
        await manager.stop(device_id)

    asyncio.run(scenario())


def test_adapter_drop_loses_and_restores_the_link():
    _fresh()

    async def scenario():
        runtime.set_loop(asyncio.get_running_loop())
        device_id = db.create_device("Drop", "vehicle")["id"]
        seen: list = []
        listen = _listener(seen)
        bus.add_listener(listen)
        try:
            session = await manager.start(device_id, mode="simulator", scenario="adapter_drop")
            for _ in range(55):
                await session.push_sample()
            await manager.stop(device_id)
        finally:
            bus.remove_listener(listen)

        ticks = [message for message in seen if message.get("type") == "telemetry_tick"]
        assert any(tick["connected"] is False for tick in ticks)
        assert any(tick["connected"] is True for tick in ticks[-6:])
        assert all(not tick.get("dtcs") for tick in ticks)
        dropped = next(tick for tick in ticks if tick["connected"] is False)
        assert "dropped" in (dropped.get("error") or "").lower()

    asyncio.run(scenario())
