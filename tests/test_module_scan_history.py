"""Scan history for one vehicle profile.

The module panel shows the newest scan, but the table keeps every scan. The
history route lists them newest first with the counts and the codes each scan
reported, so the owner can see whether a code is new or was there before.

Each scan also carries ``new_codes`` and ``gone_codes``: the difference against
the older scan below it, which is the direction the panel shows. These tests
cover the order, counts, codes, that difference, the limit and a missing
vehicle.
"""

from __future__ import annotations

from app import db


def _device(client, name="1998 Honda CR-V"):
    return client.post("/api/devices", json={"name": name}).json()["id"]


def _payload(*codes: str) -> dict:
    return {
        "provider": {"id": "generic-obd", "source": "generic-obd", "state": "ready"},
        "generated_at": "2026-12-14T00:00:00Z",
        "summary": {
            "modules": 2,
            "answered": 1,
            "refused": 0,
            "timeout": 0,
            "not_queried": 1,
            "faults_reported": len(codes),
            "faults_unknown": 1,
        },
        "modules": [
            {
                "key": "pcm",
                "name": "Engine (PCM)",
                "state": "answered",
                "dtcs": {"stored": [{"code": code, "status": "stored"} for code in codes]},
            },
            {"key": "abs", "name": "ABS / VSA", "state": "not_queried", "dtcs": {}},
        ],
        "notes": [],
    }


def test_history_lists_scans_newest_first_with_counts_and_codes(client):
    device = _device(client)
    first = db.add_module_scan(device, "generic-obd", _payload("P0301"))
    second = db.add_module_scan(device, "generic-obd", _payload("P0301", "P0420"))
    third = db.add_module_scan(device, "generic-obd", _payload("P0420"))

    response = client.get(f"/api/devices/{device}/modules/scans")
    assert response.status_code == 200
    scans = response.json()["scans"]
    assert [row["id"] for row in scans] == [third["id"], second["id"], first["id"]]

    newest = scans[0]
    assert newest["answered"] == 1
    assert newest["not_queried"] == 1
    assert newest["codes_reported"] == 1
    assert newest["codes"] == ["P0420"]
    assert scans[1]["codes"] == ["P0301", "P0420"]

    # Each scan is compared with the older scan below it.
    assert scans[0]["new_codes"] == []
    assert scans[0]["gone_codes"] == ["P0301"]
    assert scans[1]["new_codes"] == ["P0420"]
    assert scans[1]["gone_codes"] == []
    # The oldest row has nothing below it to compare with.
    assert scans[2]["new_codes"] == []
    assert scans[2]["gone_codes"] == []


def test_history_honours_the_limit_and_keeps_the_newest(client):
    device = _device(client)
    for index in range(4):
        db.add_module_scan(device, "generic-obd", _payload(f"P030{index}"))

    scans = client.get(f"/api/devices/{device}/modules/scans?limit=2").json()["scans"]
    assert len(scans) == 2
    assert scans[0]["codes"] == ["P0303"]
    assert scans[1]["codes"] == ["P0302"]


def test_history_keeps_a_scan_that_read_nothing_honest(client):
    device = _device(client)
    db.add_module_scan(device, "generic-obd", _payload())
    scan = client.get(f"/api/devices/{device}/modules/scans").json()["scans"][0]
    assert scan["codes"] == []
    assert scan["not_queried"] == 1


def test_a_scan_that_only_timed_out_is_not_a_clean_engine(client):
    device = _device(client)
    payload = _payload()
    payload["modules"] = [
        {"key": key, "name": key.upper(), "state": "timeout", "dtcs": {}}
        for key in ("pcm", "abs", "srs")
    ]
    payload["summary"] = {
        "modules": 3, "answered": 0, "refused": 0, "timeout": 3,
        "not_queried": 0, "faults_reported": 0, "faults_unknown": 0,
    }
    db.add_module_scan(device, "generic-obd", payload)

    car = client.get("/api/fleet").json()["cars"][0]
    assert car["codes_reported"] == 0
    assert car["codes_answered"] == 0
    assert car["codes_not_read"] == 3


def test_history_is_per_vehicle(client):
    crv = _device(client, "1998 Honda CR-V")
    hrv = _device(client, "2023 Honda HR-V")
    db.add_module_scan(crv, "generic-obd", _payload("P0301"))

    assert len(client.get(f"/api/devices/{crv}/modules/scans").json()["scans"]) == 1
    assert client.get(f"/api/devices/{hrv}/modules/scans").json()["scans"] == []


def test_history_unknown_device_answers_404(client):
    assert client.get("/api/devices/9999/modules/scans").status_code == 404
