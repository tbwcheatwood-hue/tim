"""Ring buffer, driveway scenarios, snapshot persistence, and diagnosis payload."""

from app.services.extensions.obd import RingBuffer, decode_dtc_bytes, decode_pid_value
from app.services.extensions.obd_simulator import SCENARIOS, sample_scenario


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


def test_five_fault_scenarios():
    assert set(SCENARIOS) == {
        "healthy_idle",
        "vacuum_leak_p0171",
        "misfire_cyl3_p0303",
        "overheating_thermostat_p0128",
        "lazy_o2_sensor_p0133",
    }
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
