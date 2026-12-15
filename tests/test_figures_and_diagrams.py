"""Saved diagrams, manual relink, vehicle isolation, and the removed HUD."""

from __future__ import annotations

import asyncio
import time

import httpx
from fastapi.testclient import TestClient
from fpdf import FPDF

from app import db
from app.main import app
from app.services.manual_service import manual_path


def _pdf(pages: list[str]) -> bytes:
    pdf = FPDF()
    for text in pages:
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.multi_cell(0, 8, text)
    return bytes(pdf.output())


def _image_only_pdf(pages: int = 2) -> bytes:
    pdf = FPDF()
    for _ in range(pages):
        pdf.add_page()
        pdf.rect(20, 20, 120, 80)
        pdf.line(20, 20, 140, 100)
    return bytes(pdf.output())


def _device(client, name: str = "1998 Honda CR-V", **extra) -> int:
    payload = {
        "name": name,
        "kind": "vehicle",
        "year": 1998,
        "make": "Honda",
        "model": "CR-V",
        "engine_code": "B20B",
    }
    payload.update(extra)
    response = client.post("/api/devices", json=payload)
    assert response.status_code == 200
    return response.json()["id"]


def _upload(client, device_id: int, data: bytes, name: str = "crv.pdf") -> dict:
    response = client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": (name, data, "application/pdf")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_saved_figure_survives_a_restart(client):
    device_id = _device(client)
    manual = _upload(
        client,
        device_id,
        _pdf(["Exploded view of the intake manifold. Figure 6-12.", "Cylinder head bolt torque: 63 Nm."]),
    )
    created = client.post(
        f"/api/devices/{device_id}/figures",
        json={
            "manual_id": manual["id"],
            "title": "Intake manifold exploded",
            "page_index": 0,
            "printed_page": "6-12",
            "crop": {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.4},
        },
    )
    assert created.status_code == 200, created.text
    figure = created.json()
    assert figure["crop"] == {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.4}
    assert figure["manual_missing"] is False
    assert figure["manual_filename"] == "crv.pdf"

    with TestClient(app) as restarted:
        again = restarted.get(f"/api/figures/{figure['id']}")
        assert again.status_code == 200
        body = again.json()
        assert body["title"] == "Intake manifold exploded"
        assert body["page_index"] == 0
        assert body["printed_page"] == "6-12"
        assert body["crop"] == figure["crop"]
        page = restarted.get(f"/api/manuals/{manual['id']}/file")
        assert page.status_code == 200
        assert page.content.startswith(b"%PDF")


def test_two_figures_on_one_page(client):
    device_id = _device(client)
    manual = _upload(client, device_id, _pdf(["Figure 1 left. Figure 2 right."]))
    left = client.post(
        f"/api/devices/{device_id}/figures",
        json={"manual_id": manual["id"], "title": "Left figure", "page_index": 0, "crop": {"x": 0, "y": 0, "w": 0.5, "h": 1}},
    )
    right = client.post(
        f"/api/devices/{device_id}/figures",
        json={"manual_id": manual["id"], "title": "Right figure", "page_index": 0, "crop": {"x": 0.5, "y": 0, "w": 0.5, "h": 1}},
    )
    assert left.status_code == 200 and right.status_code == 200
    figures = client.get(f"/api/devices/{device_id}/figures").json()
    assert len(figures) == 2
    assert {figure["page_index"] for figure in figures} == {0}
    assert {figure["crop"]["x"] for figure in figures} == {0.0, 0.5}


def test_figures_and_diagnostics_do_not_leak_between_vehicles(client):
    crv = _device(client, "1998 Honda CR-V")
    hrv = _device(client, "2023 Honda HR-V", year=2023, model="HR-V", engine_code="L15B7")
    manual = _upload(client, crv, _pdf(["Exploded view of the intake manifold."]))
    figure = client.post(
        f"/api/devices/{crv}/figures",
        json={"manual_id": manual["id"], "title": "CR-V intake", "page_index": 0},
    )
    assert figure.status_code == 200

    assert client.get(f"/api/devices/{hrv}/figures").json() == []
    assert client.get(f"/api/devices/{hrv}/manuals").json() == []
    crossed = client.post(
        f"/api/devices/{hrv}/figures",
        json={"manual_id": manual["id"], "title": "Wrong car", "page_index": 0},
    )
    assert crossed.status_code == 400

    client.post(f"/api/devices/{hrv}/telemetry/start", json={"mode": "simulator", "scenario": "healthy_idle"})
    assert client.post(f"/api/devices/{hrv}/telemetry/snapshot").status_code == 200
    assert client.get(f"/api/devices/{crv}/telemetry/snapshots").json() == []
    assert client.get(f"/api/devices/{hrv}/telemetry/snapshots").json()


def test_image_only_pdf_can_be_cropped_without_ocr(client):
    device_id = _device(client)
    manual = _upload(client, device_id, _image_only_pdf(2), "scanned.pdf")
    assert manual["page_count"] == 2
    assert client.get(f"/api/devices/{device_id}/pages/suggest?q=exploded").json()["suggestions"] == []
    figure = client.post(
        f"/api/devices/{device_id}/figures",
        json={
            "manual_id": manual["id"],
            "title": "Scanned figure",
            "page_index": 1,
            "crop": {"x": 0.2, "y": 0.2, "w": 0.6, "h": 0.5},
        },
    )
    assert figure.status_code == 200
    assert figure.json()["page_index"] == 1


def test_missing_manual_can_be_relinked_and_checked(client):
    device_id = _device(client)
    original = _pdf(["page one", "page two"])
    manual = _upload(client, device_id, original)
    figure = client.post(
        f"/api/devices/{device_id}/figures",
        json={"manual_id": manual["id"], "title": "Saved crop", "page_index": 1},
    ).json()
    path = manual_path(db.get_manual(manual["id"]))
    path.unlink()

    listed = client.get(f"/api/devices/{device_id}/manuals").json()
    assert listed[0]["file_missing"] is True
    assert client.get(f"/api/devices/{device_id}/figures").json()[0]["manual_missing"] is True

    wrong = client.post(
        f"/api/manuals/{manual['id']}/relink",
        files={"file": ("other.pdf", _pdf(["only one page"]), "application/pdf")},
    )
    assert wrong.status_code == 409
    assert not path.exists(), "a different manual is not swapped in silently"

    # Same page count, different content: the hash check catches it.
    same_count = client.post(
        f"/api/manuals/{manual['id']}/relink",
        files={"file": ("other.pdf", _pdf(["other one", "other two"]), "application/pdf")},
    )
    assert same_count.status_code == 409
    assert "different content" in same_count.json()["detail"]
    assert not path.exists()

    not_pdf = client.post(
        f"/api/manuals/{manual['id']}/relink",
        files={"file": ("notes.txt", b"not a pdf", "text/plain")},
    )
    assert not_pdf.status_code == 400

    good = client.post(
        f"/api/manuals/{manual['id']}/relink",
        files={"file": ("crv.pdf", original, "application/pdf")},
    )
    assert good.status_code == 200
    assert good.json()["verified"] is True
    assert path.exists()
    assert path.read_bytes() == original
    assert client.get(f"/api/figures/{figure['id']}").json()["manual_missing"] is False

    shorter = client.post(
        f"/api/manuals/{manual['id']}/relink?confirm_page_count=true",
        files={"file": ("crv.pdf", _pdf(["only one page"]), "application/pdf")},
    )
    assert shorter.status_code == 200
    assert shorter.json()["verified"] is False
    assert shorter.json()["adjusted_figures"] == 1
    assert client.get(f"/api/figures/{figure['id']}").json()["page_index"] == 0


def test_figure_page_must_stay_inside_the_manual(client):
    device_id = _device(client)
    manual = _upload(client, device_id, _pdf(["page one", "page two"]))
    figure = client.post(
        f"/api/devices/{device_id}/figures",
        json={"manual_id": manual["id"], "title": "Inside", "page_index": 1},
    ).json()
    outside = client.patch(f"/api/figures/{figure['id']}", json={"page_index": 9})
    assert outside.status_code == 400
    assert client.get(f"/api/figures/{figure['id']}").json()["page_index"] == 1


def test_diagnostics_work_with_no_manual(client):
    device_id = _device(client)
    assert client.get(f"/api/devices/{device_id}/manuals").json() == []
    started = client.post(
        f"/api/devices/{device_id}/telemetry/start",
        json={"mode": "simulator", "scenario": "vacuum_leak_p0171"},
    )
    assert started.status_code == 200
    assert started.json()["source_mode"] == "simulator"
    snapshot = client.post(f"/api/devices/{device_id}/telemetry/snapshot")
    assert snapshot.status_code == 200
    assert snapshot.json()["root_causes"]
    assert snapshot.json()["source_mode"] == "simulator"
    match = client.get(f"/api/devices/{device_id}/manual-match?q=maf_sensor").json()
    assert match["match"] is None
    saved = client.get(f"/api/devices/{device_id}/telemetry/snapshots").json()
    assert saved[0]["source_mode"] == "simulator"
    page = client.get(f"/devices/{device_id}").text
    assert "Verified specs" in page
    assert 'id="spec-list"' in page
    assert 'id="legend-suggestions"' in page


def test_verified_spec_gives_an_open_in_manual_link(client):
    device_id = _device(client)
    manual = _upload(client, device_id, _pdf(["Intake manifold nut torque: 22 Nm."]))
    db.upsert_spec(device_id, "Intake manifold nut torque", "22", "Nm", 1, manual["id"], None, 0, "intake_manifold")
    unverified = client.get(f"/api/devices/{device_id}/manual-match?q=intake_manifold").json()
    assert unverified["match"] is None

    spec = next(item for item in client.get(f"/api/devices/{device_id}/specs").json() if item["name"] == "Intake manifold nut torque")
    client.post(f"/api/specs/{spec['id']}/verify")
    verified = client.get(f"/api/devices/{device_id}/manual-match?q=intake_manifold").json()
    assert verified["match"]["manual_id"] == manual["id"]
    assert verified["match"]["page_index"] == 0


def test_auto_mode_never_falls_back_to_simulation(client):
    device_id = _device(client)
    started = client.post(
        f"/api/devices/{device_id}/telemetry/start",
        json={"mode": "auto", "scenario": "healthy_idle"},
    )
    assert started.status_code == 200
    body = started.json()
    assert body["source_mode"] == "auto"
    assert body["connected"] is False
    assert body["error"]


def test_hud_is_gone_and_legacy_links_redirect(client):
    device_id = _device(client)
    page = client.get(f"/devices/{device_id}")
    assert page.status_code == 200
    assert "Parts &amp; Diagrams" in page.text
    assert "Launch T.I.M. HUD" not in page.text
    assert "hud-toggle" not in page.text
    assert 'id="explode"' not in page.text
    assert "lab3d" not in page.text

    legacy = client.get(f"/devices/{device_id}?hud=1", follow_redirects=False)
    assert legacy.status_code == 307
    assert legacy.headers["location"] == f"/devices/{device_id}"
    assert client.get(f"/devices/{device_id}/hud", follow_redirects=False).status_code == 307

    assert client.get("/static/js/lab3d.js").status_code == 404
    assert client.get("/static/js/device-extensions.js").status_code == 404
    assert client.get("/static/vendor/three/three.module.min.js").status_code == 404
    assert client.get("/static/js/parts-diagrams.js").status_code == 200
    assert client.get("/static/js/diagram-viewer.js").status_code == 200


def test_legend_suggestions_come_from_documented_entries(client):
    device_id = _device(client)
    manual = _upload(client, device_id, _pdf(["Legend 7: Intake manifold. Torque: 22 Nm."]))
    db.upsert_spec(device_id, "Intake manifold", "22", "Nm", 1, manual["id"], "17111-P3Y-000", 0, "intake_manifold")
    listed = client.get(f"/api/devices/{device_id}/legend?q=intake&manual_id={manual['id']}").json()["entries"]
    spec_hit = next(item for item in listed if item["part_number"] == "17111-P3Y-000")
    assert spec_hit["entry"].startswith("Intake manifold")
    assert spec_hit["page_index"] == 0
    text_hits = client.get(f"/api/devices/{device_id}/legend?q=torque&manual_id={manual['id']}").json()["entries"]
    assert any(item["source"] == "manual text" for item in text_hits)
    assert client.get(f"/api/devices/{device_id}/legend?q=intake&manual_id=999999").json()["entries"] == []


def test_upload_and_relink_do_not_block_other_routes(client):
    import app.main as main_module

    device_id = _device(client)
    original = _pdf(["page one"])
    real_ingest = main_module.ingest_pdf
    real_extract = main_module.extract_pages

    def slow_ingest(*args, **kwargs):
        time.sleep(0.4)
        return real_ingest(*args, **kwargs)

    def slow_extract(*args, **kwargs):
        time.sleep(0.4)
        return real_extract(*args, **kwargs)

    async def upload_while_serving() -> tuple[float, httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            started = time.perf_counter()
            upload = asyncio.create_task(
                http.post(
                    f"/api/devices/{device_id}/manuals",
                    files={"file": ("slow.pdf", original, "application/pdf")},
                )
            )
            await asyncio.sleep(0.02)
            health = await http.get("/api/health")
            elapsed = time.perf_counter() - started
            assert health.status_code == 200
            upload_response = await upload
            return elapsed, upload_response

    async def relink_while_serving(manual_id: int) -> tuple[float, httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            started = time.perf_counter()
            relink = asyncio.create_task(
                http.post(
                    f"/api/manuals/{manual_id}/relink",
                    files={"file": ("slow.pdf", original, "application/pdf")},
                )
            )
            await asyncio.sleep(0.02)
            health = await http.get("/api/health")
            elapsed = time.perf_counter() - started
            assert health.status_code == 200
            relink_response = await relink
            return elapsed, relink_response

    main_module.ingest_pdf = slow_ingest
    try:
        elapsed, uploaded = asyncio.run(upload_while_serving())
    finally:
        main_module.ingest_pdf = real_ingest
    assert uploaded.status_code == 200, uploaded.text
    assert elapsed < 0.25, f"upload blocked other routes for {elapsed:.2f}s"
    manual_id = uploaded.json()["id"]
    manual_path(db.get_manual(manual_id)).unlink()

    main_module.extract_pages = slow_extract
    try:
        elapsed, relinked = asyncio.run(relink_while_serving(manual_id))
    finally:
        main_module.extract_pages = real_extract
    assert relinked.status_code == 200, relinked.text
    assert relinked.json()["verified"] is True
    assert elapsed < 0.25, f"relink blocked other routes for {elapsed:.2f}s"


def test_old_snapshot_table_gains_source_mode(client):
    client.post("/api/devices", json={"name": "Old data", "kind": "vehicle"})
    db._run("ALTER TABLE telemetry_snapshots DROP COLUMN source_mode")
    before = {row["name"] for row in db._rows("PRAGMA table_info(telemetry_snapshots)")}
    assert "source_mode" not in before
    db.init_db()
    after = {row["name"] for row in db._rows("PRAGMA table_info(telemetry_snapshots)")}
    assert "source_mode" in after
