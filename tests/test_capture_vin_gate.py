"""The capture VIN gate, labels, capture replay and the vehicle bundle.

A capture belongs to one car. The profile VIN is the only proof, so a clear
mismatch is refused and a profile without a VIN must ask the owner once.
"""

from __future__ import annotations

import json

from app import db

CAPTURE = {
    "format": "tim-honda-capture/1",
    "kind": "drive",
    "created_at": "2026-12-14T10:00:00Z",
    "vehicle": {"vin": "JHLRD2840WC123456", "year": 1998, "make": "Honda", "model": "CR-V"},
    "provider": {"id": "fixture", "version": "0.8.3", "source": "honda-enhanced"},
    "modules": [],
    "samples": [
        {"t": 0.0, "rpm": 800, "load_pct": 20, "signals": {"coolant_temp_c": 88}},
        {"t": 1.0, "rpm": 1600, "load_pct": 40, "signals": {"coolant_temp_c": 90}},
        {"t": 5.0, "rpm": 2400, "load_pct": 60, "signals": {"coolant_temp_c": 92}},
    ],
}

OTHER_VIN_CAPTURE = {**CAPTURE, "vehicle": {**CAPTURE["vehicle"], "vin": "3CZRU6H30XM700001"}}


def _device(client, name="1998 Honda CR-V", vin=None):
    device_id = client.post("/api/devices", json={"name": name}).json()["id"]
    if vin:
        db.upsert_vehicle(device_id, {"vin": vin})
    return device_id


def _upload(client, device_id, document=None, filename="drive.json", force=False):
    data = {"force": "true"} if force else None
    return client.post(
        f"/api/devices/{device_id}/captures",
        files={"file": (filename, json.dumps(document or CAPTURE).encode(), "application/json")},
        data=data,
    )


# ------------------------------------------------------------------- VIN gate ----

def test_matching_vin_imports_without_a_question(client):
    device = _device(client, vin="JHLRD2840WC123456")
    reply = _upload(client, device)
    assert reply.status_code == 200, reply.text
    assert len(client.get(f"/api/devices/{device}/captures").json()["captures"]) == 1


def test_a_clear_mismatch_is_refused_and_stores_nothing(client):
    crv = _device(client, "1998 Honda CR-V", "JHLRD2840WC123456")
    hrv = _device(client, "2023 Honda HR-V", "3CZRU6H30XM700001")
    reply = _upload(client, hrv)
    assert reply.status_code == 409
    body = reply.json()
    assert body["reason"] == "vin-mismatch"
    assert body["retryable"] is False
    assert body["vin"]["capture_vin"] != body["vin"]["profile_vin"]
    assert client.get(f"/api/devices/{hrv}/captures").json()["captures"] == []
    assert client.get(f"/api/devices/{hrv}/observed-map").json()["samples"] == 0
    # Even an explicit force cannot push a foreign capture into this car.
    forced = _upload(client, hrv, force=True)
    assert forced.status_code == 409
    assert forced.json()["reason"] == "vin-mismatch"
    assert crv != hrv  # the two profiles stay separate


def test_a_profile_without_a_vin_asks_before_it_accepts(client):
    device = _device(client, "1998 Honda CR-V")
    reply = _upload(client, device)
    assert reply.status_code == 409
    body = reply.json()
    assert body["reason"] == "vin-no-profile"
    assert body["retryable"] is True
    assert client.get(f"/api/devices/{device}/captures").json()["captures"] == []
    accepted = _upload(client, device, force=True)
    assert accepted.status_code == 200, accepted.text
    assert len(client.get(f"/api/devices/{device}/captures").json()["captures"]) == 1


def test_a_capture_without_a_vin_needs_no_question(client):
    device = _device(client, vin="JHLRD2840WC123456")
    document = {**CAPTURE, "vehicle": {"year": 1998, "make": "Honda", "model": "CR-V"}}
    reply = _upload(client, device, document)
    assert reply.status_code == 200, reply.text


def test_the_same_file_is_not_imported_twice(client):
    device = _device(client, vin="JHLRD2840WC123456")
    assert _upload(client, device).status_code == 200
    duplicate = _upload(client, device)
    assert duplicate.status_code == 409
    assert duplicate.json()["reason"] == "duplicate"
    assert len(client.get(f"/api/devices/{device}/captures").json()["captures"]) == 1
    # A deliberate second copy is still possible, for two identical runs.
    again = _upload(client, device, filename="drive-2.json", force=True)
    assert again.status_code == 200


# --------------------------------------------------------- labels and replay ----

def test_a_capture_can_be_labelled_and_annotated(client):
    device = _device(client, vin="JHLRD2840WC123456")
    capture_id = _upload(client, device).json()["capture"]["id"]
    reply = client.patch(f"/api/captures/{capture_id}", json={"label": "after plugs", "note": "hot idle"})
    assert reply.status_code == 200
    row = client.get(f"/api/devices/{device}/captures").json()["captures"][0]
    assert row["label"] == "after plugs"
    assert row["note"] == "hot idle"
    cleared = client.patch(f"/api/captures/{capture_id}", json={"label": ""})
    assert cleared.status_code == 200
    assert client.get(f"/api/devices/{device}/captures").json()["captures"][0]["label"] == ""
    # The note survives a label-only edit.
    assert client.get(f"/api/devices/{device}/captures").json()["captures"][0]["note"] == "hot idle"
    assert client.patch("/api/captures/999", json={"label": "x"}).status_code == 404


def test_a_capture_replays_in_the_bay_without_becoming_a_recording(client):
    device = _device(client, vin="JHLRD2840WC123456")
    capture_id = _upload(client, device).json()["capture"]["id"]
    reply = client.post(f"/api/devices/{device}/captures/{capture_id}/replay")
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["ok"] is True
    assert body["active"] is True
    assert body["session_id"]
    # The throwaway session must not show up in the owner's recordings.
    assert client.get(f"/api/devices/{device}/telemetry/recordings").json()["recordings"] == []
    # It copies the file's own samples, so the map must not count them twice.
    map_doc = client.get(f"/api/devices/{device}/observed-map?days=0").json()
    assert map_doc["sources"] == {"live": 0, "replay": 0, "import": len(CAPTURE["samples"])}
    client.post(f"/api/devices/{device}/telemetry/replay/control", json={"action": "stop"})
    # Deleting the capture takes its replay session with it.
    assert client.delete(f"/api/captures/{capture_id}").status_code == 200
    sessions = db.list_sessions(device)
    assert [row for row in sessions if row["source_mode"] == "capture"] == []


def test_a_vehicle_with_no_replay_never_says_finished(client):
    device = _device(client)
    status = client.get(f"/api/devices/{device}/telemetry/replay").json()
    assert status["active"] is False
    assert status["finished"] is False


def test_a_capture_of_another_vehicle_does_not_replay_here(client):
    crv = _device(client, "1998 Honda CR-V", "JHLRD2840WC123456")
    hrv = _device(client, "2023 Honda HR-V", "3CZRU6H30XM700001")
    capture_id = _upload(client, crv).json()["capture"]["id"]
    assert client.post(f"/api/devices/{hrv}/captures/{capture_id}/replay").status_code == 404


# -------------------------------------------------------- recordings and specs ----

def test_a_recording_can_be_deleted_and_a_capture_session_cannot(client):
    device = _device(client, vin="JHLRD2840WC123456")
    session_id = db.create_session(device, "recording", {}, "test")
    db.add_telemetry_samples(session_id, [(0.0, "rpm", 800.0), (1.0, "rpm", 900.0)])
    assert client.get(f"/api/devices/{device}/telemetry/recordings").json()["recordings"]
    reply = client.delete(f"/api/devices/{device}/telemetry/recordings/{session_id}")
    assert reply.status_code == 200
    assert client.get(f"/api/devices/{device}/telemetry/recordings").json()["recordings"] == []
    assert db.count_telemetry_samples(session_id) == 0
    assert client.delete(f"/api/devices/{device}/telemetry/recordings/{session_id}").status_code == 404

    capture_id = _upload(client, device, {**CAPTURE, "vehicle": {**CAPTURE["vehicle"], "vin": "JHLRD2840WC123456"}}).json()["capture"]["id"]
    client.post(f"/api/devices/{device}/captures/{capture_id}/replay")
    capture_session = [row["id"] for row in db.list_sessions(device) if row["source_mode"] == "capture"][0]
    refused = client.delete(f"/api/devices/{device}/telemetry/recordings/{capture_session}")
    assert refused.status_code == 400
    client.post(f"/api/devices/{device}/telemetry/replay/control", json={"action": "stop"})


def test_a_recording_that_is_still_running_cannot_be_deleted(client):
    from app.services.extensions.obd import start_recording, stop_recording

    device = _device(client, vin="JHLRD2840WC123456")
    started = start_recording(device, "bench pull")
    session_id = started["session_id"]
    try:
        # The recorder would keep writing into a row that no longer exists.
        refused = client.delete(f"/api/devices/{device}/telemetry/recordings/{session_id}")
        assert refused.status_code == 409
        assert "still running" in refused.json()["detail"]
        assert db.get_session(session_id) is not None
    finally:
        stop_recording()
    assert client.delete(f"/api/devices/{device}/telemetry/recordings/{session_id}").status_code == 200


def test_a_torque_spec_records_its_manual_edition(client):
    device = _device(client)
    reply = client.post(
        f"/api/devices/{device}/spec-sheet",
        json={"category": "torque", "spec_key": "head bolt", "spec_value": "61", "unit": "Nm",
              "manual_page": 42, "manual_id": 7},
    )
    assert reply.status_code == 200, reply.text
    assert reply.json()["manual_id"] == 7
    assert reply.json()["manual_page"] == 42


# -------------------------------------------------------- bundle, storage, fleet ----

def test_the_vehicle_bundle_redacts_every_vin(client):
    device = _device(client, "1998 Honda CR-V", "JHLRD2840WC123456")
    _upload(client, device)
    reply = client.get(f"/api/devices/{device}/export-bundle")
    assert reply.status_code == 200
    bundle = reply.json()
    assert bundle["format"] == "tim-vehicle-bundle/1"
    assert bundle["captures"] and bundle["captures"][0]["capture"]["vehicle"]["vin"] == "VIN redacted"
    assert "JHLRD2840WC123456" not in reply.text
    assert bundle["device"]["name"] == "1998 Honda CR-V"


def test_storage_and_fleet_report_the_two_cars(client):
    crv = _device(client, "1998 Honda CR-V", "JHLRD2840WC123456")
    _device(client, "2023 Honda HR-V", "3CZRU6H30XM700001")
    _upload(client, crv)
    session_id = db.create_session(crv, "recording", {}, "test")
    db.add_telemetry_samples(session_id, [(0.0, "rpm", 800.0)])
    db.end_session(session_id, {})

    storage = client.get("/api/storage").json()
    assert storage["db_bytes"] > 0
    crv_row = [row for row in storage["devices"] if row["device_id"] == crv][0]
    assert crv_row["captures"] == 1
    assert crv_row["capture_bytes"] > 0
    assert crv_row["samples"] == 1

    fleet = client.get("/api/fleet").json()["cars"]
    assert len(fleet) == 2
    crv_car = [car for car in fleet if car["device_id"] == crv][0]
    assert crv_car["captures"] == 1
    assert crv_car["recordings"] == 1
    assert crv_car["last_recording"]
    # No scan yet: the fleet card must not say "0 codes".
    assert crv_car["codes_reported"] is None
