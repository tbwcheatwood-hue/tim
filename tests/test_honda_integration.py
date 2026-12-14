"""Two-vehicle garage and the optional Honda provider.

Covers the provider boundary (read-only, one adapter owner), the module scan
honesty rules, imported captures, the observed engine map, per-vehicle
separation and a provider switch while a recording is running.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import textwrap

import pytest

from app import db
from app.config import settings
from app.services.providers import AdapterBusy, ReadOnlyViolation, Request, leases, registry
from app.services.providers.honda import BRIDGE_API, HondaExternalProvider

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

BRIDGE = textwrap.dedent(
    '''
    import json, sys
    READ_ONLY = True
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            print(json.dumps({"ok": False, "error": "bad json"}), flush=True)
            continue
        op = request.get("op")
        if op not in {"describe", "scan", "read_dtcs", "read_live", "read_freeze", "read_readiness", "read_vin"}:
            print(json.dumps({"ok": False, "error": "write refused"}), flush=True)
            continue
        if op == "describe":
            print(json.dumps({"ok": True, "api": "tim-honda-provider/1", "read_only": READ_ONLY,
                              "provider": {"id": "fake", "label": "Fake Honda", "version": "9.9",
                                           "transports": ["socketcan"]}}), flush=True)
        elif op == "scan":
            print(json.dumps({"ok": True, "modules": [
                {"key": "pgmfi", "name": "PGM-FI", "state": "answered", "latency_ms": 12,
                 "dtcs": {"stored": [{"code": "P0301", "description": "Misfire cylinder 1"}],
                          "pending": [], "permanent": []},
                 "readiness": {"ready": False, "monitors": [{"name": "catalyst", "status": "not ready"}]}},
                {"key": "abs", "name": "ABS/VSA", "state": "refused", "detail": "Refused the service"},
                {"key": "srs", "name": "SRS", "state": "timeout", "detail": "No reply"},
            ]}), flush=True)
        else:
            print(json.dumps({"ok": True, "values": {}}), flush=True)
    '''
)


@pytest.fixture(autouse=True)
def clean_providers(monkeypatch):
    registry.reset()
    monkeypatch.setattr(settings, "honda_provider", "", raising=False)
    yield
    registry.reset()


def bridge_script(tmp_path, body: str = BRIDGE) -> str:
    path = tmp_path / "honda-bridge"
    path.write_text(f"#!{sys.executable}\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def vehicle(client, name: str) -> int:
    reply = client.post("/api/devices", json={"name": name})
    assert reply.status_code == 200, reply.text
    return reply.json()["id"]


def import_capture(client, device_id: int, document: dict | None = None) -> dict:
    data = json.dumps(document or CAPTURE).encode()
    # These tests are about the capture itself, not the VIN gate, and their
    # profiles carry no VIN: force accepts the file into this vehicle.
    return client.post(
        f"/api/devices/{device_id}/captures",
        files={"file": ("drive.json", data, "application/json")},
        data={"force": "true"},
    )


# ----------------------------------------------------------------- boundary ----

@pytest.mark.parametrize(
    "op",
    ["clear_dtcs", "actuate_fan", "write_vtc", "reset_cluster", "security_access", "flash_ecu", "service_34"],
)
def test_write_operations_are_refused_before_a_provider_sees_them(op):
    with pytest.raises(ReadOnlyViolation):
        Request(op)
    with pytest.raises(ReadOnlyViolation):
        Request(op, timeout_ms=10)


def test_adapter_has_one_owner():
    leases.acquire("elm327", "honda:1")
    with pytest.raises(AdapterBusy):
        leases.acquire("elm327", "honda:2")
    assert "elm327" in leases.release("honda:1")
    leases.acquire("elm327", "honda:2")
    leases.release("honda:2")


def test_bridge_that_declares_writes_is_rejected(tmp_path, monkeypatch):
    script = bridge_script(tmp_path, BRIDGE.replace("READ_ONLY = True", "READ_ONLY = False"))
    monkeypatch.setattr(settings, "honda_provider", script, raising=False)
    provider = HondaExternalProvider(script, 1)
    with pytest.raises(Exception):
        provider.handshake()
    assert provider.describe().state == "failed"
    assert "read_only" in provider.describe().reason


def test_bridge_wrong_api_is_rejected(tmp_path):
    script = bridge_script(tmp_path, BRIDGE.replace("tim-honda-provider/1", "something/2"))
    provider = HondaExternalProvider(script, 1)
    with pytest.raises(Exception):
        provider.handshake()
    assert provider.describe().state == "failed"


def test_malformed_module_from_bridge_is_refused(tmp_path):
    body = BRIDGE.replace('"state": "answered"', '"state": "possibly fine"')
    script = bridge_script(tmp_path, body)
    provider = HondaExternalProvider(script, 1)
    provider.handshake()
    with pytest.raises(Exception):
        provider.scan(Request("scan"))


def test_scan_falls_back_to_generic_when_the_bridge_fails(client, monkeypatch, tmp_path):
    broken = tmp_path / "broken"
    broken.write_text("#!/bin/sh\nexit 3\n")
    broken.chmod(broken.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(settings, "honda_provider", str(broken), raising=False)
    device_id = vehicle(client, "1998 CR-V")
    payload = client.get(f"/api/devices/{device_id}/modules").json()
    assert payload["provider"]["source"] == "generic-obd"
    assert payload["modules"] == [] or all(m["source"] == "generic-obd" for m in payload["modules"])


# ------------------------------------------------------------------- modules ----

def test_no_session_never_reports_no_faults(client):
    device_id = vehicle(client, "1998 Honda CR-V")
    payload = client.get(f"/api/devices/{device_id}/modules").json()
    assert payload["modules"] == []
    assert payload["summary"]["faults_reported"] == 0
    scan = client.post(f"/api/devices/{device_id}/modules/scan").json()
    pcm = next(m for m in scan["modules"] if m["key"] == "pcm")
    assert pcm["state"] == "not_queried"
    assert "not_queried" in {m["state"] for m in scan["modules"]}
    assert scan["summary"]["faults_unknown"] >= 1
    assert scan["summary"]["faults_reported"] == 0


def test_generic_scan_marks_unreadable_modules(client):
    device_id = vehicle(client, "2023 Honda HR-V")
    client.post(f"/api/devices/{device_id}/telemetry/start", json={"mode": "simulator"})
    scan = client.post(f"/api/devices/{device_id}/modules/scan").json()
    pcm = next(m for m in scan["modules"] if m["key"] == "pcm")
    assert pcm["state"] == "answered"
    assert pcm["source"] == "generic-obd"
    abs_module = next(m for m in scan["modules"] if m["key"] == "abs_vsa")
    assert abs_module["state"] == "not_queried"
    assert "Honda-enhanced" in abs_module["detail"]
    assert scan["summary"]["answered"] == 1
    assert scan["summary"]["faults_unknown"] >= 1
    client.post(f"/api/devices/{device_id}/telemetry/stop")


def test_honda_bridge_results_are_labelled(client, monkeypatch, tmp_path):
    script = bridge_script(tmp_path)
    monkeypatch.setattr(settings, "honda_provider", script, raising=False)
    device_id = vehicle(client, "2023 HR-V enhanced")
    scan = client.post(f"/api/devices/{device_id}/modules/scan").json()
    assert scan["provider"]["source"] == "honda-enhanced"
    answered = next(m for m in scan["modules"] if m["state"] == "answered")
    assert answered["source"] == "honda-enhanced"
    assert answered["dtcs"]["stored"][0]["code"] == "P0301"
    refused = next(m for m in scan["modules"] if m["state"] == "refused")
    assert refused["dtcs"]["stored"] == []
    assert scan["summary"]["faults_unknown"] >= 2


def test_scans_and_providers_are_per_vehicle(client, monkeypatch, tmp_path):
    script = bridge_script(tmp_path)
    crv = vehicle(client, "1998 Honda CR-V")
    hrv = vehicle(client, "2023 Honda HR-V")
    monkeypatch.setattr(settings, "honda_provider", script, raising=False)
    client.post(f"/api/devices/{crv}/modules/scan")
    assert db.latest_module_scan(crv) is not None
    assert db.latest_module_scan(hrv) is None
    assert client.get(f"/api/devices/{hrv}/modules").json()["modules"] == []


# ------------------------------------------------------------------ switching ----

def test_switch_releases_the_adapter_and_keeps_vehicles_apart(client):
    crv = vehicle(client, "1998 CR-V switch")
    hrv = vehicle(client, "2023 HR-V switch")
    client.post(f"/api/devices/{crv}/telemetry/start", json={"mode": "simulator"})
    started = client.post(f"/api/devices/{crv}/telemetry/record/start", json={"notes": "crv drive"})
    assert started.status_code == 200, started.text
    status = client.post(f"/api/devices/{crv}/provider/switch").json()
    assert status["released"] == []
    assert status["provider"]["source"] == "generic-obd"
    client.post(f"/api/devices/{crv}/telemetry/record/stop")
    client.post(f"/api/devices/{crv}/telemetry/stop")
    # Nothing the first car recorded can land on the second profile.
    assert db.list_recordings(hrv) == []
    assert all(row["device_id"] == crv for row in db.list_recordings(crv))


# ------------------------------------------------------------------- captures ----

def test_capture_import_redacts_vin_and_keeps_gaps(client):
    device_id = vehicle(client, "1998 Honda CR-V logs")
    reply = import_capture(client, device_id)
    assert reply.status_code == 200, reply.text
    capture_id = reply.json()["capture"]["id"]
    assert reply.json()["capture"]["vehicle"]["vin"] != "JHLRD2840WC123456"
    detail = client.get(f"/api/captures/{capture_id}").json()
    assert detail["duration_s"] == 5.0
    assert any(gap[0] == 1.0 and gap[1] == 5.0 for gap in detail["gaps"])
    export = client.get(f"/api/captures/{capture_id}/export").json()
    assert export["document"]["vehicle"]["vin"] == "VIN redacted"
    assert export["document"]["vehicle"]["vin_redacted"] is True


@pytest.mark.parametrize(
    "mutate",
    [
        lambda doc: doc.update({"format": "something/2"}),
        lambda doc: doc.update({"kind": "tune"}),
        lambda doc: doc["samples"].reverse(),
        lambda doc: doc["modules"].append({"key": "pcm", "state": "clear"}),
        lambda doc: doc.update({"events": [{"op": "clear_dtcs"}]}),
    ],
)
def test_bad_captures_are_refused(client, mutate):
    device_id = vehicle(client, "Reject zone")
    document = json.loads(json.dumps(CAPTURE))
    mutate(document)
    reply = import_capture(client, device_id, document)
    assert reply.status_code == 400
    assert db.list_captures(device_id) == []


def test_captures_cannot_cross_vehicles(client):
    first = vehicle(client, "A")
    second = vehicle(client, "B")
    capture_a = import_capture(client, first).json()["capture"]["id"]
    capture_b = import_capture(client, second).json()["capture"]["id"]
    assert client.get(f"/api/devices/{first}/captures").json()["captures"][0]["id"] == capture_a
    compare = client.get(f"/api/devices/{first}/captures/compare?capture={capture_a}&baseline={capture_b}")
    assert compare.status_code in {400, 404}


def test_capture_comparison_is_for_one_vehicle(client):
    device_id = vehicle(client, "Compare car")
    first = import_capture(client, device_id).json()["capture"]["id"]
    richer = json.loads(json.dumps(CAPTURE))
    richer["samples"] = [
        {"t": 0.0, "rpm": 900, "load_pct": 20, "signals": {"coolant_temp_c": 91}},
        {"t": 10.0, "rpm": 4500, "load_pct": 45, "signals": {"coolant_temp_c": 95}},
    ]
    second = import_capture(client, device_id, richer).json()["capture"]["id"]
    payload = client.get(
        f"/api/devices/{device_id}/captures/compare?capture={second}&baseline={first}"
    ).json()
    signals = {row["signal"]: row for row in payload["signals"]}
    assert signals["rpm"]["baseline"] == pytest.approx((800 + 1600 + 2400) / 3)
    assert signals["rpm"]["delta"] > 0
    assert "not a diagnosis" in payload["note"]


# -------------------------------------------------------------- observed map ----

def test_observed_map_is_empty_without_recordings(client):
    device_id = vehicle(client, "Empty observed")
    payload = client.get(f"/api/devices/{device_id}/observed-map").json()
    assert payload["samples"] == 0
    assert all(cell is None for row in payload["cells"] for cell in row)
    assert "not a stored fuel table" in payload["note"]


def test_observed_map_counts_imported_samples(client):
    device_id = vehicle(client, "Observed with drive")
    import_capture(client, device_id)
    payload = client.get(f"/api/devices/{device_id}/observed-map?signal=coolant_temp_c").json()
    assert payload["samples"] == 3
    assert payload["sources"]["import"] == 3
    assert payload["signal"] == "coolant_temp_c"
    filled = [cell for row in payload["cells"] for cell in row if cell]
    assert len(filled) == 3
    assert all(isinstance(cell["mean"], float) for cell in filled)


# --------------------------------------------------------------------- routes ----

def test_no_vehicle_write_route_exists(client):
    paths = [route.path.lower() for route in client.app.routes if hasattr(route, "path")]
    for path in paths:
        for word in ("clear", "actuate", "flash", "relearn", "write"):
            assert word not in path, f"{path} looks like a write path"
