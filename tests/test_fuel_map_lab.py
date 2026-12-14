"""Fuel map lab and multi-vehicle garage acceptance checks.

Covers the release checks: two vehicles without a VIN keep their logs and maps
apart, a known map and fixture log produce a draft, one cell is accepted and one
rejected, undo restores a decision, the export holds the diff, the baseline file
never changes, a wrong calibration and thin data block edits, and there is no
route by which the model or the lab can write to a vehicle.
"""

from __future__ import annotations

import hashlib
import json

RPM_BINS = [800, 1200, 1600, 2000, 2400, 2800, 3200, 3600]
LOAD_BINS = [10, 20, 30, 40, 50, 60, 70, 80]
CALIBRATION = "37820-P2A-A01"


def baseline_cells() -> list[list[float]]:
    return [[round(6.0 + 0.5 * r + 0.05 * c, 2) for c in range(len(RPM_BINS))] for r in range(len(LOAD_BINS))]


def known_map(**overrides) -> dict:
    data = {
        "format": "tim-fuel-map/1",
        "name": "Known baseline",
        "calibration_id": CALIBRATION,
        "ecu": "P2A",
        "units": "ms",
        "value": "injector pulse width",
        "rpm_bins": RPM_BINS,
        "load_bins": LOAD_BINS,
        "cells": baseline_cells(),
        "limits": {"min": 4.0, "max": 12.0, "max_delta_pct": 5.0, "min_samples": 10},
    }
    data.update(overrides)
    return data


def fuel_log(calibration: str | None = CALIBRATION) -> str:
    """Three well covered cells at +8% total trim and one thin cell."""
    lines = ["rpm,load_pct,stft_pct,ltft_pct,map_kpa,o2_v,calibration"]
    covered = [(1200, 30), (2000, 40), (2400, 50)]
    for rpm, load in covered:
        for _ in range(20):
            row = f"{rpm},{load},3.0,5.0,45,0.82"
            lines.append(row + (f",{calibration}" if calibration else ",,"))
    for _ in range(3):  # below min_samples: must stay held
        lines.append(f"3600,80,3.0,5.0,92,0.86" + (f",{calibration}" if calibration else ",,"))
    return "\n".join(lines) + "\n"


def make_vehicle(client, name: str) -> int:
    reply = client.post("/api/devices", json={"name": name, "kind": "vehicle"})
    assert reply.status_code == 200, reply.text
    return reply.json()["id"]


def import_map(client, device_id: int, data: dict | None = None, name: str = "Baseline") -> dict:
    payload = json.dumps(data or known_map()).encode()
    reply = client.post(
        f"/api/devices/{device_id}/maps",
        files={"file": ("baseline.json", payload, "application/json")},
        data={"name": name},
    )
    assert reply.status_code == 200, reply.text
    return reply.json()["map"]


def add_log(client, map_id: int, text: str) -> dict:
    reply = client.post(
        f"/api/maps/{map_id}/logs",
        files={"file": ("log.csv", text.encode(), "text/csv")},
    )
    assert reply.status_code == 200, reply.text
    return reply.json()


def draft(client, map_id: int) -> dict:
    reply = client.post(f"/api/maps/{map_id}/draft")
    assert reply.status_code == 200, reply.text
    return reply.json()["revision"]


def cell(client, revision_id: int, r: int, c: int, action: str) -> dict:
    reply = client.post(f"/api/revisions/{revision_id}/cells", json={"r": r, "c": c, "action": action})
    assert reply.status_code == 200, reply.text
    return reply.json()["revision"]


# ------------------------------------------------------------------ garage ----

def test_two_vehicles_without_vin_keep_logs_and_maps_apart(client):
    first = client.post("/api/devices", json={"name": "", "nickname": "Shop truck", "fuel_type": "petrol"}).json()
    second = client.post(
        "/api/devices",
        json={"name": "", "year": 1998, "make": "Honda", "model": "CR-V", "fuel_type": "petrol"},
    ).json()
    assert first["name"] == "Shop truck" and first["nickname"] == "Shop truck"
    assert second["name"] == "1998 Honda CR-V"
    assert first["id"] != second["id"]

    map_a = import_map(client, first["id"], name="Truck baseline")
    add_log(client, map_a["id"], fuel_log())
    draft(client, map_a["id"])

    assert client.get(f"/api/devices/{second['id']}/maps").json()["maps"] == []
    own = client.get(f"/api/devices/{first['id']}/maps").json()["maps"]
    assert [row["name"] for row in own] == ["Truck baseline"]

    detail = client.get(f"/api/maps/{map_a['id']}").json()
    assert detail["map"]["device_id"] == first["id"]
    assert len(detail["logs"]) == 1 and len(detail["revisions"]) == 1

    # The second vehicle cannot inherit the first one's recordings.
    assert client.get(f"/api/devices/{second['id']}/telemetry/recordings").json()["recordings"] == []


def test_vehicle_match_is_reported_and_never_assumed(client):
    device_id = make_vehicle(client, "No VIN profile")
    match = client.get(f"/api/devices/{device_id}/vehicle-match").json()
    assert match["state"] in {"no-profile-vin", "unknown"}
    assert match["profile_vin"] is None or match["state"] == "unknown"
    assert "cannot be checked" in match["reason"]


# --------------------------------------------------------------- fuel lab ----

def test_draft_accept_reject_undo_and_export(client):
    device_id = make_vehicle(client, "Tune bench")
    map_row = import_map(client, device_id)
    add_log(client, map_row["id"], fuel_log())

    analysis = client.post(f"/api/maps/{map_row['id']}/analyse").json()["analysis"]
    assert analysis["blocked_reason"] is None
    proposed = [c for c in analysis["cells"] if c["state"] == "proposed"]
    assert len(proposed) == 3
    assert all(abs(c["delta_pct"]) <= 5.0 + 1e-6 for c in proposed)
    held = [c for c in analysis["cells"] if c["state"] == "held"]
    thin = next(c for c in held if c["r"] == 7 and c["c"] == 7)
    assert thin["samples"] == 3 and "samples" in thin["reason"]

    revision = draft(client, map_row["id"])
    first, second = proposed[0], proposed[1]
    accepted = cell(client, revision["id"], first["r"], first["c"], "accept")
    assert accepted["decisions"][f"{first['r']}-{first['c']}"]["status"] == "accepted"
    rejected = cell(client, revision["id"], second["r"], second["c"], "reject")
    assert rejected["decisions"][f"{second['r']}-{second['c']}"]["status"] == "rejected"
    # A rejected cell is back at the baseline but stays in the review list so
    # the reviewer can undo the decision.
    rejected_row = next(c for c in rejected["changes"] if c["r"] == second["r"] and c["c"] == second["c"])
    assert rejected_row["decision"] == "rejected"
    assert rejected_row["new"] == rejected_row["old"] == second["baseline"]
    undone = cell(client, revision["id"], second["r"], second["c"], "undo")
    assert undone["decisions"][f"{second['r']}-{second['c']}"]["status"] == "proposed"
    assert undone["cells"][second["r"]][second["c"]] == second["proposed"]

    saved = client.post(f"/api/revisions/{revision['id']}/save", json={"label": "Cruise review"}).json()
    assert saved["revision"]["state"] == "saved" and saved["revision"]["label"] == "Cruise review"

    export = client.get(f"/api/revisions/{revision['id']}/export").json()["export"]
    assert export["baseline_sha256"] == map_row["sha256"]
    assert export["calibration_id"] == CALIBRATION
    # Every cell that differs from the baseline is exported with its decision:
    # the accepted one, and the two the reviewer has not answered yet.
    assert len(export["changes"]) == 3
    accepted_change = next(c for c in export["changes"] if c["r"] == first["r"] and c["c"] == first["c"])
    assert accepted_change["old"] == first["baseline"] and accepted_change["new"] == first["proposed"]
    assert accepted_change["evidence"]["stft_mean"] is not None
    assert accepted_change["decision"] == "accepted"
    restored = next(c for c in export["changes"] if c["r"] == second["r"] and c["c"] == second["c"])
    assert restored["decision"] == "proposed" and restored["new"] == second["proposed"]
    assert "not a safe-to-flash" in export["disclaimer"]
    assert export["csv"].startswith("rpm,load_pct,old,new,delta_pct,decision")


def test_baseline_is_immutable(client):
    device_id = make_vehicle(client, "Immutable check")
    map_row = import_map(client, device_id)
    original = hashlib.sha256(json.dumps(map_row["cells"]).encode()).hexdigest()
    add_log(client, map_row["id"], fuel_log())
    revision = draft(client, map_row["id"])
    proposed = next(c for c in revision["decisions"].values() if c["status"] == "proposed")
    row = next(int(key.split("-")[0]) for key, value in revision["decisions"].items() if value is proposed)
    column = next(int(key.split("-")[1]) for key, value in revision["decisions"].items() if value is proposed)
    cell(client, revision["id"], row, column, "accept")
    client.get(f"/api/revisions/{revision['id']}/export")

    after = client.get(f"/api/maps/{map_row['id']}").json()["map"]
    assert hashlib.sha256(json.dumps(after["cells"]).encode()).hexdigest() == original
    assert after["sha256"] == map_row["sha256"]
    assert after["cells"] == map_row["cells"]


def test_incompatible_calibration_blocks_edits(client):
    device_id = make_vehicle(client, "Wrong calibration")
    map_row = import_map(client, device_id)
    add_log(client, map_row["id"], fuel_log(calibration="37820-P2A-B02"))
    analysis = client.post(f"/api/maps/{map_row['id']}/analyse").json()["analysis"]
    assert analysis["blocked_reason"] and "37820-P2A-B02" in analysis["blocked_reason"]
    assert analysis["summary"]["editable"] == 0
    revision = draft(client, map_row["id"])
    assert revision["change_count"] == 0


def test_missing_limits_and_sparse_data_block_edits(client):
    device_id = make_vehicle(client, "No limits")
    no_limits = known_map(limits={"min": None, "max": None, "max_delta_pct": None, "min_samples": 10})
    map_row = import_map(client, device_id, no_limits)
    add_log(client, map_row["id"], fuel_log())
    analysis = client.post(f"/api/maps/{map_row['id']}/analyse").json()["analysis"]
    assert "max_delta_pct" in analysis["blocked_reason"]
    assert analysis["summary"]["editable"] == 0

    other = make_vehicle(client, "Sparse logs")
    sparse_map = import_map(client, other)
    add_log(client, sparse_map["id"], "rpm,load_pct,stft_pct,ltft_pct\n1200,30,3,5\n1200,30,3,5\n")
    sparse = client.post(f"/api/maps/{sparse_map['id']}/analyse").json()["analysis"]
    assert sparse["summary"]["editable"] == 0
    assert all("required samples" in c["reason"] for c in sparse["cells"] if c["samples"] < 10)


def test_no_log_means_no_draft_change(client):
    device_id = make_vehicle(client, "Empty bench")
    map_row = import_map(client, device_id)
    analysis = client.post(f"/api/maps/{map_row['id']}/analyse").json()["analysis"]
    assert "No log" in analysis["blocked_reason"]
    revision = draft(client, map_row["id"])
    assert revision["change_count"] == 0


def test_bad_import_is_rejected(client):
    device_id = make_vehicle(client, "Bad files")
    wrong_format = client.post(
        f"/api/devices/{device_id}/maps",
        files={"file": ("map.json", json.dumps({"format": "something-else"}).encode(), "application/json")},
    )
    assert wrong_format.status_code == 400
    ragged = known_map()
    ragged["cells"] = ragged["cells"][:-1]
    bad_rows = client.post(
        f"/api/devices/{device_id}/maps",
        files={"file": ("map.json", json.dumps(ragged).encode(), "application/json")},
    )
    assert bad_rows.status_code == 400


def test_ai_and_lab_have_no_vehicle_write_path(client):
    app = client.app
    paths = {(route.path, ",".join(sorted(route.methods or []))) for route in app.routes if hasattr(route, "methods")}
    write_words = ("flash", "write", "upload-ecu", "program", "burn")
    for path, methods in paths:
        for word in write_words:
            assert word not in path.lower(), f"{path} looks like an ECU write path"
    fuel_routes = {path for path, _ in paths if "/maps" in path or "/revisions" in path}
    assert fuel_routes, "the fuel map routes must exist"
    for path in fuel_routes:
        assert "ecu" not in path.lower()

    # The only cell mutation the API accepts is a review decision.
    device_id = make_vehicle(client, "Review only")
    map_row = import_map(client, device_id)
    add_log(client, map_row["id"], fuel_log())
    revision = draft(client, map_row["id"])
    invented = client.post(
        f"/api/revisions/{revision['id']}/cells",
        json={"r": 0, "c": 0, "action": "set_value"},
    )
    assert invented.status_code == 422

    # A saved revision is a record, not a live calibration: no further edits.
    client.post(f"/api/revisions/{revision['id']}/save", json={"label": "Locked"})
    locked = client.post(
        f"/api/revisions/{revision['id']}/cells",
        json={"r": 0, "c": 0, "action": "accept"},
    )
    assert locked.status_code == 409
