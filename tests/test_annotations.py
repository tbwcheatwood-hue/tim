"""Diagram annotation service and routes (tested on a small app with the router)."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from fpdf import FPDF

from app import db
from app.routers.annotations import router


def _pdf(pages: list[str]) -> bytes:
    pdf = FPDF()
    for text in pages:
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.multi_cell(0, 8, text)
    return bytes(pdf.output())


def _make_app() -> TestClient:
    db.reset_db()
    test_app = FastAPI()
    test_app.include_router(router)
    return TestClient(test_app)


def _figure(client, pages: int = 2) -> dict:
    from app.services.manual_service import ingest_pdf

    device = db.create_device("Annotated car", kind="vehicle")
    manual = ingest_pdf(device["id"], "crv.pdf", _pdf(["page one", "page two"][:pages]))
    figure = db.add_figure(device["id"], manual["id"], "Cylinder head", 0)
    return figure


def test_annotation_crud_and_validation():
    with _make_app() as client:
        figure = _figure(client)
        url = f"/api/figures/{figure['id']}/annotations"
        assert client.get(url).json() == {"annotations": []}

        created = client.post(url, json={"page_index": 0, "x": 0.4, "y": 0.6, "kind": "torque", "text": " 63 Nm "})
        assert created.status_code == 201, created.text
        item = created.json()
        assert item["figure_id"] == figure["id"]
        assert item["kind"] == "torque"
        assert item["text"] == "63 Nm"
        assert item["x"] == 0.4 and item["y"] == 0.6
        assert item["created_at"]

        second = client.post(url, json={"page_index": 1, "x": 0.1, "y": 0.2, "kind": "part", "text": "17111-P3Y-000"})
        assert second.status_code == 201
        listed = client.get(url).json()["annotations"]
        assert [entry["text"] for entry in listed] == ["63 Nm", "17111-P3Y-000"]

        assert client.post(url, json={"page_index": 0, "x": 1.4, "y": 0.2, "text": "bad"}).status_code == 400
        assert client.post(url, json={"page_index": 0, "x": 0.2, "y": 0.2, "text": "   "}).status_code == 400
        assert client.post(url, json={"page_index": 0, "x": 0.2, "y": 0.2, "kind": "bogus", "text": "x"}).status_code == 400
        assert client.post(url, json={"page_index": 5, "x": 0.2, "y": 0.2, "text": "x"}).status_code == 400
        assert client.post(url, json={"page_index": -1, "x": 0.2, "y": 0.2, "text": "x"}).status_code in {400, 422}
        assert client.post("/api/figures/99999/annotations", json={"page_index": 0, "x": 0.2, "y": 0.2, "text": "x"}).status_code == 404
        assert client.get("/api/figures/99999/annotations").status_code == 404

        removed = client.delete(f"/api/annotations/{item['id']}")
        assert removed.status_code == 200
        assert removed.json() == {"ok": True}
        assert client.delete(f"/api/annotations/{item['id']}").status_code == 404
        remaining = client.get(url).json()["annotations"]
        assert [entry["text"] for entry in remaining] == ["17111-P3Y-000"]


def test_deleting_a_figure_removes_its_annotations():
    with _make_app() as client:
        figure = _figure(client)
        created = client.post(
            f"/api/figures/{figure['id']}/annotations",
            json={"page_index": 0, "x": 0.5, "y": 0.5, "kind": "note", "text": "Check the dowel"},
        )
        assert created.status_code == 201
        db.delete_figure(figure["id"])
        assert client.get(f"/api/figures/{figure['id']}/annotations").status_code == 404
        assert db._rows("SELECT id FROM figure_annotations WHERE figure_id = ?", (figure["id"],)) == []
        assert client.delete(f"/api/annotations/{created.json()['id']}").status_code == 404
