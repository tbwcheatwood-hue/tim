"""Part hotspots, spec binding, FTS5 deep links, pins, and DTC-to-mesh mapping."""

import pytest
from fpdf import FPDF

from app import db
from app.services.dtc_dictionary import DTC_MESH_MAP


def _device(client):
    response = client.post("/api/devices", json={"name": "Lab", "kind": "vehicle", "model3d_id": "inline4_engine"})
    assert response.status_code == 200
    return response.json()["id"]


def _write_lines(pdf: FPDF, lines: tuple[str, ...] | list[str]) -> None:
    for line in lines:
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(0, 8, line, new_x="LMARGIN", new_y="NEXT")


def _pdf(text: str) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=14)
    _write_lines(pdf, [text])
    return bytes(pdf.output())


def _manual_pdf() -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    _write_lines(
        pdf,
        (
            "Cylinder Head",
            "Cylinder head bolt torque: 63 Nm. Tighten in sequence.",
            "Lubrication",
            "Engine oil capacity: 3.8 L with filter.",
        ),
    )
    return bytes(pdf.output())


def test_hotspot_crud_and_dtc_mesh_map(client):
    device_id = _device(client)
    saved = client.put(
        f"/api/devices/{device_id}/parts/maf_sensor",
        json={
            "display_name": "MAF sensor",
            "subsystem": "intake",
            "spec_query": "intake manifold",
            "manual_page": 18,
            "part_number": "37980-P2J-003",
            "service_interval": "48000 km",
            "dtc_codes": ["P0171"],
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["hotspot"]["manual_page"] == 18
    assert body["dtc_definitions"][0]["code"] == "P0171"
    assert "maf_sensor" in body["dtc_definitions"][0]["primary_meshes"]
    assert DTC_MESH_MAP["P0171"]["primary"][0] == "maf_sensor"

    listed = client.get(f"/api/devices/{device_id}/parts")
    assert any(item["mesh_name"] == "maf_sensor" for item in listed.json())

    deleted = client.delete(f"/api/devices/{device_id}/parts/maf_sensor")
    assert deleted.status_code == 200
    after = client.get(f"/api/devices/{device_id}/parts/maf_sensor")
    assert after.json()["hotspot"] is None


def test_spec_and_manual_binding(client):
    device_id = _device(client)
    upload = client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": ("manual.pdf", _pdf("Intake manifold nut torque: 22 Nm. Keep the gasket dry."), "application/pdf")},
    )
    assert upload.status_code == 200
    assert upload.json()["page_count"] == 1
    client.put(
        f"/api/devices/{device_id}/parts/intake_manifold",
        json={"display_name": "Intake manifold", "spec_query": "intake manifold", "manual_page": 1, "dtc_codes": ["P0171"]},
    )
    part = client.get(f"/api/devices/{device_id}/parts/intake_manifold").json()
    assert part["hotspot"]["manual_page"] == 1
    assert any("22" in spec["value"] for spec in part["specs"])
    query = client.post(f"/api/devices/{device_id}/query", json={"question": "intake manifold nut torque"})
    assert query.status_code == 200
    assert query.json()["results"]
    assert query.json()["results"][0]["page_num"] == 1


def test_fts_search_extracts_spec_sheet_and_pins(client):
    device_id = _device(client)
    upload = client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": ("service.pdf", _manual_pdf(), "application/pdf")},
    )
    assert upload.status_code == 200
    manual_id = upload.json()["id"]

    search = client.get(f"/api/devices/{device_id}/search", params={"q": "cylinder head torque"})
    assert search.status_code == 200
    hits = search.json()["results"]
    assert hits
    best = hits[0]
    assert best["page_num"] == 1
    assert best["manual_id"] == manual_id
    assert f"/viewer/{device_id}?manual={manual_id}&page=1" in best["deep_link"]
    assert "q=" in best["deep_link"]
    if db.has_fts5():
        assert "<mark>" in best["snippet"]
        assert best["section_heading"]

    sheet = client.get(f"/api/devices/{device_id}/spec-sheet").json()["specs"]
    torque = [row for row in sheet if row["spec_value"] == "63"]
    assert torque, sheet
    assert torque[0]["unit"] in {"Nm", "N.m"}
    assert torque[0]["manual_page"] == 1
    assert torque[0]["part_3d_id"] == "cylinder_head"
    capacity = [row for row in sheet if row["spec_value"] == "3.8"]
    assert capacity
    assert capacity[0]["manual_page"] == 1

    filtered = client.get(f"/api/devices/{device_id}/spec-sheet", params={"category": "torque"}).json()["specs"]
    assert filtered and all(row["category"] == "torque" for row in filtered)

    lookup = client.get(f"/api/devices/{device_id}/spec-lookup", params={"q": "cylinder head"}).json()["specs"]
    assert lookup

    pin = client.post(
        f"/api/devices/{device_id}/pins",
        json={"manual_id": manual_id, "page_num": 1, "label": "head bolts"},
    )
    assert pin.status_code == 200
    assert pin.json()["page_num"] == 1
    pins = client.get(f"/api/devices/{device_id}/pins").json()["pins"]
    assert len(pins) == 1
    pinned = client.get(f"/api/devices/{device_id}/pins/search", params={"q": "oil"}).json()["results"]
    assert pinned[0]["pinned"] is True
    assert pinned[0]["manual_id"] == manual_id
    removed = client.delete(f"/api/manual-pins/{pins[0]['id']}")
    assert removed.status_code == 200
    assert client.get(f"/api/devices/{device_id}/pins").json()["pins"] == []

    reindex = client.post(f"/api/devices/{device_id}/manuals/reindex")
    assert reindex.status_code == 200
    assert reindex.json()["manuals"] == 1
    assert reindex.json()["pages"] >= 1
    if db.has_fts5():
        assert reindex.json()["fts"] is True

    if not db.has_fts5():
        pytest.skip("this SQLite build has no FTS5 module, LIKE fallback was used")

    viewer = client.get(f"/viewer/{device_id}", params={"manual": manual_id, "page": 1, "q": "torque"})
    assert viewer.status_code == 200
    assert "torque" in viewer.text


def test_hostile_search_text_never_raises(client):
    """FTS5 ``MATCH`` syntax in user text must never reach SQLite raw."""
    device_id = _device(client)
    upload = client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": ("svc.pdf", _manual_pdf(), "application/pdf")},
    )
    assert upload.status_code == 200
    hostile = [
        "-", ":", '"', "*", "(", ")", "^", "NEAR", "OR", "AND", "NOT",
        "torque -", 'head "bolts', "NEAR(torque)", "cyl*", "***", "head):*",
        "x" * 300, "   ", '"unterminated', "a OR b NEAR/2 c", "\\", "%", "_",
    ]
    for query in hostile:
        found = client.get(f"/api/devices/{device_id}/search", params={"q": query})
        assert found.status_code == 200, (query, found.status_code, found.text[:300])
        assert isinstance(found.json()["results"], list)
        asked = client.post(f"/api/devices/{device_id}/query", json={"question": query})
        assert asked.status_code == 200, query
        assert isinstance(asked.json()["results"], list)
        pinned = client.get(f"/api/devices/{device_id}/pins/search", params={"q": query})
        assert pinned.status_code == 200, query

    # A trailing wildcard is a prefix search, not FTS5 syntax.
    assert client.get(f"/api/devices/{device_id}/search", params={"q": "cylinder"}).json()["results"]
    assert client.get(f"/api/devices/{device_id}/search", params={"q": "cyl*"}).json()["results"]


def test_manual_upload_sanitizes_the_stored_name(client):
    from app.config import settings

    device_id = _device(client)
    folder = settings.upload_dir / str(device_id)
    traversal = client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": ("../../escape.pdf", _pdf("Brake rotor torque: 120 Nm."), "application/pdf")},
    )
    assert traversal.status_code == 200
    assert traversal.json()["filename"] == "escape.pdf"
    assert {path.parent for path in folder.iterdir()} == {folder}
    assert not (settings.upload_dir.parent / "escape.pdf").exists()
    manual_id = traversal.json()["id"]
    assert client.get(f"/api/manuals/{manual_id}/file").status_code == 200

    assert client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": ("manual.svg", b"<svg/>", "image/svg+xml")},
    ).status_code == 400
    assert client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": ("manual.pdf", b"<html>not a pdf</html>", "application/pdf")},
    ).status_code == 400
    # A refused ingest leaves no manual row behind.
    assert len(client.get(f"/api/devices/{device_id}/manuals").json()) == 1
