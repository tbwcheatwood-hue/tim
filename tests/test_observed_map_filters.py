"""The observed map filters: a time window and a source list.

Both only change what the map shows. A capture imported for a vehicle counts in
``sources.import``; ``?sources=live`` must hide it; ``?days=7`` must drop an old
capture but keep a recent one. Coverage is reported by the server, so the UI can
print it instead of computing it again.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

TODAY = datetime.now(timezone.utc)


def capture_document(created_at: str = "2026-12-14T10:00:00Z") -> dict:
    return {
        "format": "tim-honda-capture/1",
        "kind": "drive",
        "created_at": created_at,
        "vehicle": {"vin": "JHLRD2840WC123456", "year": 1998, "make": "Honda", "model": "CR-V"},
        "provider": {"id": "fixture", "version": "0.8.3", "source": "honda-enhanced"},
        "modules": [],
        "samples": [
            {"t": 0.0, "rpm": 800, "load_pct": 20, "signals": {"coolant_temp_c": 88}},
            {"t": 1.0, "rpm": 1600, "load_pct": 40, "signals": {"coolant_temp_c": 90}},
            {"t": 5.0, "rpm": 2400, "load_pct": 60, "signals": {"coolant_temp_c": 92}},
        ],
    }


def vehicle(client, name: str = "1998 Honda CR-V") -> int:
    reply = client.post("/api/devices", json={"name": name})
    assert reply.status_code == 200, reply.text
    return reply.json()["id"]


def import_capture(client, device_id: int, document: dict | None = None) -> int:
    data = json.dumps(document or capture_document()).encode()
    reply = client.post(
        f"/api/devices/{device_id}/captures",
        files={"file": ("drive.json", data, "application/json")},
        # The profile has no VIN in these tests, so the VIN gate asks first.
        data={"force": "true"},
    )
    assert reply.status_code == 200, reply.text
    return reply.json()["capture"]["id"]


def observed(client, device_id: int, query: str = ""):
    return client.get(f"/api/devices/{device_id}/observed-map{query}").json()


def test_imported_capture_counts_in_the_import_source(client):
    device_id = vehicle(client)
    import_capture(client, device_id)
    payload = observed(client, device_id)
    assert payload["samples"] == 3
    assert payload["sources"]["import"] == 3
    assert payload["sources"]["live"] == 0


def test_sources_live_hides_the_imported_samples(client):
    device_id = vehicle(client)
    import_capture(client, device_id)
    payload = observed(client, device_id, "?sources=live")
    assert payload["samples"] == 0
    assert payload["sources"]["import"] == 0
    assert payload["coverage"]["cells"] == 0
    assert payload["coverage"]["pct"] == 0
    assert all(cell is None for row in payload["cells"] for cell in row)


def test_days_7_keeps_a_capture_taken_today(client):
    device_id = vehicle(client)
    import_capture(client, device_id, capture_document(TODAY.isoformat()))
    payload = observed(client, device_id, "?days=7")
    assert payload["samples"] == 3
    assert payload["filters"]["days"] == 7


def test_days_7_drops_an_old_capture_and_all_time_keeps_it(client):
    device_id = vehicle(client)
    old = (TODAY - timedelta(days=200)).isoformat()
    import_capture(client, device_id, capture_document(old))

    windowed = observed(client, device_id, "?days=7")
    assert windowed["samples"] == 0
    assert windowed["sources"]["import"] == 0

    all_time = observed(client, device_id)
    assert all_time["samples"] == 3
    assert all_time["sources"]["import"] == 3


def test_coverage_matches_the_filled_cells(client):
    device_id = vehicle(client)
    import_capture(client, device_id)
    payload = observed(client, device_id)
    filled = sum(1 for row in payload["cells"] for cell in row if cell is not None)
    coverage = payload["coverage"]
    assert coverage["cells"] == filled == 3
    assert coverage["total"] == len(payload["load_bins"]) * len(payload["rpm_bins"])
    assert coverage["pct"] == round(filled / coverage["total"] * 100.0, 1)


def test_unknown_signal_falls_back_to_rpm(client):
    device_id = vehicle(client)
    import_capture(client, device_id)
    for name in ("not_a_signal", "", "rpm "):
        payload = observed(client, device_id, f"?signal={name}")
        assert payload["signal"] == "rpm"
