"""Garage workspaces: Bay payload, PID control, diagnostics, console, VIN."""

import asyncio

import pytest

from app import db
from app.services.extensions.obd import manager


def _device(client) -> int:
    response = client.post("/api/devices", json={"name": "Garage", "kind": "vehicle"})
    assert response.status_code == 200
    return response.json()["id"]


def _start(client, device_id: int, scenario: str = "healthy_idle") -> None:
    started = client.post(
        f"/api/devices/{device_id}/telemetry/start",
        json={"mode": "simulator", "scenario": scenario},
    )
    assert started.status_code == 200, started.text


def _tick(device_id: int, ticks: int = 3) -> None:
    """Runs the simulator loop by hand: TestClient alone cannot advance it."""

    async def scenario():
        from app.services import runtime

        runtime.set_loop(asyncio.get_running_loop())
        session = manager.get(device_id)
        assert session is not None
        for _ in range(ticks):
            await session.push_sample()

    asyncio.run(scenario())


def test_bay_payload_without_a_session(client):
    device_id = _device(client)
    payload = client.get(f"/api/devices/{device_id}/bay").json()
    assert payload["source"] == "none"
    assert payload["adapter"]["state"] == "disconnected"
    assert payload["adapter"]["voltage_unavailable"] is True
    keys = {row["key"] for row in payload["pids"]}
    assert {"rpm", "coolant_temp_c", "battery_v"} <= keys
    assert payload["graphs"] == [[], [], [], []]


def test_bay_pin_pause_and_graph(client):
    device_id = _device(client)
    _start(client, device_id)
    _tick(device_id)
    payload = client.get(f"/api/devices/{device_id}/bay").json()
    assert payload["source"] in {"live", "replay"}
    rpm = next(row for row in payload["pids"] if row["key"] == "rpm")
    assert rpm["supported"] is True
    assert rpm["value"] is not None
    assert rpm["state"] in {"demo", "live"}

    paused = client.post(f"/api/devices/{device_id}/pids/rpm", json={"paused": True})
    assert paused.status_code == 200
    rpm = next(row for row in paused.json()["pids"] if row["key"] == "rpm")
    assert rpm["paused"] is True
    assert rpm["state"] == "paused"

    unpinned = client.post(f"/api/devices/{device_id}/pids/rpm", json={"pinned": False})
    assert unpinned.status_code == 200
    assert next(row for row in unpinned.json()["pids"] if row["key"] == "rpm")["pinned"] is False

    graphed = client.post(f"/api/devices/{device_id}/pids/rpm", json={"graph_slot": 2})
    assert graphed.status_code == 200
    assert "rpm" in graphed.json()["graphs"][2]

    cleared = client.post(f"/api/devices/{device_id}/pids/rpm", json={"graph_slot": None})
    assert cleared.status_code == 200
    assert "rpm" not in cleared.json()["graphs"][2]

    assert client.post(f"/api/devices/{device_id}/pids/nope", json={"pinned": True}).status_code == 400
    assert client.post(f"/api/devices/{device_id}/pids/rpm", json={"graph_slot": 9}).status_code == 400


def test_pid_toggle_needs_a_session(client):
    device_id = _device(client)
    response = client.post(f"/api/devices/{device_id}/pids/rpm", json={"pinned": True})
    assert response.status_code == 409


def test_diagnostics_healthy_has_no_active_fault(client):
    device_id = _device(client)
    _start(client, device_id, "healthy_idle")
    _tick(device_id)
    payload = client.get(f"/api/devices/{device_id}/diagnostics").json()
    assert payload["source"]["kind"] == "simulator"
    assert payload["mil"] is False
    assert payload["counts"]["stored"] == 0
    labels = [
        row["state_label"]
        for group in (payload["codes"]["stored"], payload["codes"]["pending"], payload["codes"]["permanent"])
        for row in group
    ]
    assert all("Active" not in label for label in labels)
    assert payload["readiness"]["disclaimer"]
    assert payload["freeze_frames"] == []


def test_diagnostics_vacuum_leak_categories_readiness_and_mode06(client):
    device_id = _device(client)
    _start(client, device_id, "vacuum_leak")
    _tick(device_id)
    payload = client.get(f"/api/devices/{device_id}/diagnostics").json()
    assert payload["mil"] is True
    stored = [row["code"] for row in payload["codes"]["stored"]]
    assert "P0171" in stored
    assert payload["counts"]["stored"] >= 1
    assert payload["freeze_frames"], payload
    frame = payload["freeze_frames"][0]
    assert frame["available"] is True
    assert frame["code"] == "P0171"
    assert frame["values"], frame

    monitors = {row["id"]: row["state"] for row in payload["readiness"]["monitors"]}
    assert monitors
    assert "ready" in monitors.values() or "not_ready" in monitors.values()
    assert all(state in {"ready", "not_ready", "not_supported"} for state in monitors.values())

    rows = payload["mode06"]
    assert rows, payload
    for row in rows:
        assert row["result"] in {"pass", "fail", "incomplete", "unknown"}
        if not row["trustworthy"]:
            assert row["near_limit"] is False
            assert row["result"] == "unknown"
        if row["near_limit"]:
            assert row["trustworthy"] is True
            assert row["result"] == "pass"


def test_diagnostics_without_a_session_is_honest(client):
    device_id = _device(client)
    payload = client.get(f"/api/devices/{device_id}/diagnostics").json()
    assert payload["source"]["kind"] == "none"
    assert payload["counts"]["stored"] == 0
    assert payload["limitations"]


def test_console_is_read_only_and_allowlisted(client):
    device_id = _device(client)
    _start(client, device_id)
    _tick(device_id)
    blocked = client.post(f"/api/devices/{device_id}/console", json={"request": "04"})
    assert blocked.status_code == 400
    assert "read-only" in blocked.json()["detail"].lower()

    # A session that cannot send raw requests says so; it never fabricates a reply.
    allowed = client.post(f"/api/devices/{device_id}/console", json={"request": "01 0C"})
    assert allowed.status_code == 200
    body = allowed.json()
    assert body["ok"] is False
    assert body["raw"] is None
    assert "cannot send raw requests" in body["note"]

    unknown = client.post(f"/api/devices/{device_id}/console", json={"request": "0902"})
    assert unknown.status_code == 200
    assert unknown.json()["ok"] is False


def test_vin_decode_is_explicit_and_offline_safe(client, monkeypatch):
    import app.main as main_module

    class OfflineClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            raise RuntimeError("offline")

    monkeypatch.setattr(main_module.httpx, "AsyncClient", OfflineClient)
    response = client.post("/api/vin/decode", json={"vin": "2HKRW2H83JH600001"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["decoded"] is None
    assert "by hand" in body["note"]

    bad = client.post("/api/vin/decode", json={"vin": "IIIIIIIIIII"})
    assert bad.status_code == 400


def test_device_page_has_four_workspaces_and_status_strip(client):
    device_id = _device(client)
    page = client.get(f"/devices/{device_id}")
    assert page.status_code == 200
    for workspace in ("bay", "diagnose", "lab", "vehicle"):
        assert f'data-workspace="{workspace}"' in page.text
    for node in ("status-strip", "adapter-chip", "record-btn", "bay-root", "diagnose-root", "vehicle-root"):
        assert f'id="{node}"' in page.text
    assert "/static/js/garage.js" in page.text
    assert "/static/css/bay.css" in page.text
    assert "/static/css/diagnose.css" in page.text
    assert "/static/css/vehicle.css" in page.text


def test_bay_payload_marks_unsupported_pids(client):
    device_id = _device(client)
    _start(client, device_id, "low_battery")
    _tick(device_id)
    payload = client.get(f"/api/devices/{device_id}/bay").json()
    unsupported = [row for row in payload["pids"] if not row["supported"]]
    assert unsupported, payload["pids"]
    for row in unsupported:
        assert row["state"] == "unsupported"
        assert row["value"] is None
    assert payload["adapter"]["voltage"] is not None
