"""Part hotspot CRUD, spec binding, and DTC-to-mesh mapping."""

from fpdf import FPDF

from app.services.dtc_dictionary import DTC_MESH_MAP


def _device(client):
    response = client.post("/api/devices", json={"name": "Lab", "kind": "vehicle", "model3d_id": "inline4_engine"})
    assert response.status_code == 200
    return response.json()["id"]


def _pdf(text: str) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=14)
    pdf.multi_cell(0, 8, text)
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
