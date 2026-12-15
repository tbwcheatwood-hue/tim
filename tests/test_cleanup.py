"""Removing a manual or a device also removes its files, search rows, and voice history."""

from __future__ import annotations

from fpdf import FPDF
from fastapi.testclient import TestClient

from app import db
from app.config import settings
from app.main import app
from app.services.extensions.obd import manager
from app.services.manual_service import manual_path


def _pdf(pages: list[str]) -> bytes:
    pdf = FPDF()
    for text in pages:
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.multi_cell(0, 8, text)
    return bytes(pdf.output())


def _device(client, name: str = "1998 Honda CR-V") -> int:
    response = client.post(
        "/api/devices",
        json={"name": name, "kind": "vehicle", "year": 1998, "make": "Honda", "model": "CR-V", "engine_code": "B20B"},
    )
    assert response.status_code == 200
    return response.json()["id"]


def _upload(client, device_id: int, data: bytes, name: str = "crv.pdf") -> dict:
    response = client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": (name, data, "application/pdf")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_delete_manual_removes_pdf_figures_and_search_rows(client):
    device_id = _device(client)
    manual = _upload(client, device_id, _pdf(["Cylinder head bolt torque: 63 Nm."]))
    keep = _upload(client, device_id, _pdf(["Intake manifold nut torque: 22 Nm."]), "keep.pdf")
    figure = client.post(
        f"/api/devices/{device_id}/figures",
        json={"manual_id": manual["id"], "title": "Cylinder head", "page_index": 0},
    ).json()
    db.upsert_spec(device_id, "Cylinder head bolt torque", "63", "Nm", 1, manual["id"], None, 1, "cylinder_head")
    path = manual_path(db.get_manual(manual["id"]))
    assert path.exists()

    removed = client.delete(f"/api/manuals/{manual['id']}")
    assert removed.status_code == 200, removed.text
    assert not path.exists()
    assert client.get(f"/api/manuals/{manual['id']}/file").status_code == 404
    assert client.delete(f"/api/manuals/{manual['id']}").status_code == 404

    data = client.get(f"/api/devices/{device_id}").json()
    assert [item["id"] for item in data["manuals"]] == [keep["id"]]
    assert data["figures"] == []
    assert client.get(f"/api/figures/{figure['id']}").status_code == 404

    spec = next(item for item in data["specs"] if item["name"] == "Cylinder head bolt torque")
    assert spec["value"] == "63"
    assert spec["verified"] == 0
    assert spec["manual_id"] is None
    assert spec["source_page"] is None
    assert client.get(f"/api/devices/{device_id}/manual-match?q=cylinder_head").json()["match"] is None
    assert client.get(f"/api/devices/{device_id}/pages/suggest?q=cylinder+head").json()["suggestions"] == []
    results = client.post(f"/api/devices/{device_id}/query", json={"question": "cylinder head bolt torque"}).json()["results"]
    assert all("cylinder head" not in (item["text"] or "").lower() for item in results)
    assert client.get(f"/api/manuals/{keep['id']}/file").content.startswith(b"%PDF")


def test_delete_device_removes_files_and_voice_history(client):
    device_id = _device(client, "Blazer")
    other_id = _device(client, "Other")
    _upload(client, device_id, _pdf(["page one"]))
    other_manual = _upload(client, other_id, _pdf(["page one"]), "other.pdf")
    other_path = manual_path(db.get_manual(other_manual["id"]))

    audit_id = db.add_voice_log(device_id, "pull codes", "diagnostic", {"type": "action"}, "no codes")
    other_audit = db.add_voice_log(other_id, "pull codes", "diagnostic", {"type": "action"}, "no codes")
    wav = settings.audio_dir / f"{audit_id}.wav"
    wav.write_bytes(b"RIFFtest")
    other_wav = settings.audio_dir / f"{other_audit}.wav"
    other_wav.write_bytes(b"RIFFtest")
    models = settings.model_dir / str(device_id)
    models.mkdir(parents=True, exist_ok=True)
    (models / "part.bin").write_bytes(b"x")
    uploads = settings.upload_dir / str(device_id)
    assert uploads.exists()
    assert client.get(f"/api/voice/audio/{audit_id}").status_code == 200

    client.post(
        f"/api/devices/{device_id}/telemetry/start",
        json={"mode": "simulator", "scenario": "healthy_idle"},
    )
    assert manager.get(device_id) is not None

    removed = client.delete(f"/api/devices/{device_id}")
    assert removed.status_code == 200
    assert manager.get(device_id) is None
    assert client.get(f"/api/devices/{device_id}").status_code == 404
    assert not uploads.exists()
    assert not models.exists()
    assert not wav.exists()
    assert client.get(f"/api/voice/audio/{audit_id}").status_code == 404
    assert db.list_voice_log(device_id) == []
    assert db._rows("SELECT id FROM voice_audit_log WHERE device_id = ?", (device_id,)) == []

    # The other device keeps its files and history.
    assert other_path.exists()
    assert other_wav.exists()
    assert [row["id"] for row in db.list_voice_log(other_id)] == [other_audit]


def test_parts_page_has_a_remove_control_for_manuals(client):
    device_id = _device(client)
    page = client.get(f"/devices/{device_id}")
    assert page.status_code == 200
    script = client.get("/static/js/parts-diagrams.js").text
    assert 'textContent = "Remove"' in script
    assert "`/api/manuals/${manual.id}`, { method: \"DELETE\" }" in script
