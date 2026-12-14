"""Deleting an imported capture from the panel.

A capture is a read-only record, but the owner must be able to remove one they
imported by mistake. Deleting the row must also stop its samples counting in
the observed engine map, and it must not touch another vehicle.
"""

from __future__ import annotations

import json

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


def _import_capture(client, device_id, name="drive.json", created_at="2026-12-14T10:00:00Z"):
    document = {**CAPTURE, "created_at": created_at}
    response = client.post(
        f"/api/devices/{device_id}/captures",
        files={"file": (name, json.dumps(document).encode(), "application/json")},
        data={"force": "true"},
    )
    assert response.status_code == 200, response.text
    return response.json()["capture"]["id"]


def test_delete_drops_the_captures_samples_from_the_observed_map(client):
    crv = client.post("/api/devices", json={"name": "1998 Honda CR-V"}).json()["id"]
    hrv = client.post("/api/devices", json={"name": "2023 Honda HR-V"}).json()["id"]
    first = _import_capture(client, crv, "first.json")
    second = _import_capture(client, crv, "second.json", "2026-12-14T11:00:00Z")
    assert client.get(f"/api/devices/{crv}/observed-map").json()["sources"]["import"] == 6

    response = client.delete(f"/api/captures/{first}")
    assert response.status_code == 200
    assert response.json()["deleted"] == {
        "id": first, "device_id": crv, "filename": "first.json", "samples": 3,
    }

    remaining = client.get(f"/api/devices/{crv}/captures").json()["captures"]
    assert [row["id"] for row in remaining] == [second]

    observed = client.get(f"/api/devices/{crv}/observed-map").json()
    assert observed["sources"]["import"] == 3
    assert observed["samples"] == 3

    assert client.get(f"/api/captures/{first}").status_code == 404
    assert client.get(f"/api/devices/{hrv}/observed-map").json()["sources"]["import"] == 0


def test_delete_a_missing_capture_answers_404(client):
    device = client.post("/api/devices", json={"name": "1998 Honda CR-V"}).json()["id"]
    assert client.delete("/api/captures/999").status_code == 404
    capture_id = _import_capture(client, device)
    assert client.delete(f"/api/captures/{capture_id}").status_code == 200
    # A second delete is a clean 404, not a server error.
    assert client.delete(f"/api/captures/{capture_id}").status_code == 404
