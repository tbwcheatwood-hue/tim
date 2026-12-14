"""Which imported log informed a fuel-map draft.

A revision must say which logs produced it. Otherwise evidence from the
1998 CR-V and the 2023 HR-V could be confused, or a second log could look like
it was used when no cell ever read a row from it.
"""

from __future__ import annotations

import json

from app import db
from app.services import fuel_map as fm

RPM_BINS = [800, 1200, 1600, 2000, 2400, 2800, 3200, 3600]
LOAD_BINS = [10, 20, 30, 40, 50, 60, 70, 80]
CALIBRATION = "37820-P2A-A01"


def baseline_cells() -> list[list[float]]:
    return [[round(6.0 + 0.5 * r + 0.05 * c, 2) for c in range(len(RPM_BINS))] for r in range(len(LOAD_BINS))]


def known_map() -> dict:
    return {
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


def fuel_log(cells: list[tuple[int, int]], repeats: int = 20) -> str:
    lines = ["rpm,load_pct,stft_pct,ltft_pct,map_kpa,o2_v,calibration"]
    for rpm, load in cells:
        for _ in range(repeats):
            lines.append(f"{rpm},{load},3.0,5.0,45,0.82,{CALIBRATION}")
    return "\n".join(lines) + "\n"


def make_map(client, device_id: int) -> dict:
    reply = client.post(
        f"/api/devices/{device_id}/maps",
        files={"file": ("baseline.json", json.dumps(known_map()).encode(), "application/json")},
        data={"name": "Baseline"},
    )
    assert reply.status_code == 200, reply.text
    return reply.json()["map"]


def add_log(client, map_id: int, text: str, filename: str) -> dict:
    reply = client.post(
        f"/api/maps/{map_id}/logs",
        files={"file": (filename, text.encode(), "text/csv")},
    )
    assert reply.status_code == 200, reply.text
    return reply.json()


def analysis_for(map_id: int) -> dict:
    """The same inputs the draft route builds: the stored logs, analysed."""
    definition = {
        **known_map(),
        "calibration_id": CALIBRATION,
    }
    return fm.analyse(definition, db.tune_samples(map_id))


def test_a_draft_names_the_log_it_used(client):
    device = client.post("/api/devices", json={"name": "1998 Honda CR-V"}).json()["id"]
    map_row = make_map(client, device)
    log = add_log(client, map_row["id"], fuel_log([(1200, 30), (2000, 40)]), "idle-and-cruise.csv")

    analysis = analysis_for(map_row["id"])
    sources = fm.sources_for_map(map_row["id"], analysis)

    assert [source["filename"] for source in sources] == ["idle-and-cruise.csv"]
    assert sources[0]["log_id"] == log["log"]["id"]
    assert sources[0]["rows"] == log["log"]["rows"]

    draft = fm.build_draft(known_map(), analysis, None, sources)
    assert draft["analysis"]["sources"][0]["filename"] == "idle-and-cruise.csv"


def test_two_logs_are_both_named(client):
    device = client.post("/api/devices", json={"name": "1998 Honda CR-V"}).json()["id"]
    map_row = make_map(client, device)
    add_log(client, map_row["id"], fuel_log([(1200, 30)]), "low-load.csv")
    add_log(client, map_row["id"], fuel_log([(3200, 70)]), "high-load.csv")

    sources = fm.sources_for_map(map_row["id"], analysis_for(map_row["id"]))

    assert sorted(source["filename"] for source in sources) == ["high-load.csv", "low-load.csv"]


def test_the_draft_route_stores_the_logs_it_used(client):
    """The stored revision must carry the sources, not just the local draft."""
    device = client.post("/api/devices", json={"name": "1998 Honda CR-V"}).json()["id"]
    map_row = make_map(client, device)
    add_log(client, map_row["id"], fuel_log([(1200, 30), (2000, 40)]), "route-log.csv")

    reply = client.post(f"/api/maps/{map_row['id']}/draft")
    assert reply.status_code == 200, reply.text
    revision_id = reply.json()["revision"]["id"]

    stored = client.get(f"/api/revisions/{revision_id}").json()["revision"]
    assert [source["filename"] for source in stored["analysis"]["sources"]] == ["route-log.csv"]


def test_a_log_that_covers_no_cell_is_not_listed(client):
    """Rows below the map floor never reach a cell, so they are not evidence."""
    device = client.post("/api/devices", json={"name": "1998 Honda CR-V"}).json()["id"]
    map_row = make_map(client, device)
    add_log(client, map_row["id"], fuel_log([(1600, 40)]), "used.csv")
    # 200 rpm / 5% load is under the first RPM and load bins: no cell reads it.
    under_floor = ["rpm,load_pct,stft_pct,ltft_pct", *["200,5,1.0,1.0"] * 20]
    add_log(client, map_row["id"], "\n".join(under_floor) + "\n", "under-floor.csv")

    sources = fm.sources_for_map(map_row["id"], analysis_for(map_row["id"]))

    assert [source["filename"] for source in sources] == ["used.csv"]


def test_sources_survive_a_reload_of_the_revision_list(client):
    device = client.post("/api/devices", json={"name": "1998 Honda CR-V"}).json()["id"]
    map_row = make_map(client, device)
    add_log(client, map_row["id"], fuel_log([(1200, 30), (2000, 40)]), "drive.csv")

    analysis = analysis_for(map_row["id"])
    sources = fm.sources_for_map(map_row["id"], analysis)
    draft = fm.build_draft(known_map(), analysis, None, sources)
    revision = db.add_tune_revision(
        map_row["id"], device, draft["cells"], draft["decisions"], [], draft["analysis"], None,
        label="Draft",
    )

    payload = client.get(f"/api/maps/{map_row['id']}").json()
    stored = next(row for row in payload["revisions"] if row["id"] == revision["id"])
    assert [source["filename"] for source in stored["analysis"]["sources"]] == ["drive.csv"]
    assert stored["analysis"]["sources"][0]["rows"] >= 20
