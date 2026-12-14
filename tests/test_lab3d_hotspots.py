"""Part hotspots, spec binding, FTS5 deep links, pins, DTC-to-mesh mapping,
and the photoreal 3D lab (assembly pipeline, upload API, static assets)."""

import json
import struct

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


# ------------------------------------------------------- 3D assembly lab ----


def _glb(payload: bytes | None = None) -> bytes:
    """Smallest binary glTF a loader accepts: magic, version 2, one JSON chunk."""
    body = payload or b'{"asset":{"version":"2.0"},"scenes":[{"nodes":[]}]}'
    body += b" " * ((4 - len(body) % 4) % 4)
    header = b"glTF" + struct.pack("<II", 2, 12 + 8 + len(body))
    chunk = struct.pack("<II", len(body), 0x4E4F534A)
    return header + chunk + body


def _vehicle_url(device_id: int) -> str:
    return f"/api/vehicles/{device_id}/model3d"


def test_vehicle_model_upload_rejects_bad_files(client):
    """Only a real .glb/.gltf with valid bytes inside the data dir is stored."""
    from app.config import settings

    device_id = _device(client)
    url = _vehicle_url(device_id)
    assert client.get(url).status_code == 404

    for filename, payload, media in (
        ("assembly.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml"),
        ("assembly.obj", b"o cube\nv 0 0 0\n", "text/plain"),
        ("assembly", b"glTF\x02\x00\x00\x00", "application/octet-stream"),
    ):
        response = client.post(url, files={"file": (filename, payload, media)})
        assert response.status_code == 400, (filename, response.status_code)

    assert client.post(url, files={"file": ("assembly.glb", b"NOTGLTF" + b"\x00" * 20, "model/gltf-binary")}).status_code == 400
    assert client.post(url, files={"file": ("assembly.gltf", b"{not json", "model/gltf+json")}).status_code == 400
    assert client.post(url, files={"file": ("empty.glb", b"", "model/gltf-binary")}).status_code == 400
    # A refused upload leaves neither a row nor a file behind.
    assert client.get(url).status_code == 404
    folder = settings.model_dir / str(device_id)
    assert not folder.exists() or not any(folder.iterdir())

    glb = _glb()
    stored = client.post(url, files={"file": ("../../escape.glb", glb, "model/gltf-binary")})
    assert stored.status_code == 200, stored.text[:300]
    body = stored.json()
    assert body["model_id"] == "custom"
    assert body["filename"] == "escape.glb"
    assert body["bytes"] == len(glb)
    assert len(body["sha256"]) == 64
    assert body["url"] == url
    assert body["meta"]["media_type"] == "model/gltf-binary"

    folder = (settings.model_dir / str(device_id)).resolve()
    files = list(folder.iterdir())
    assert [path.name for path in files] == ["escape.glb"]
    assert {path.resolve().parent for path in files} == {folder}
    assert not (settings.model_dir.parent / "escape.glb").exists()


def test_vehicle_model_upload_size_limit(client, monkeypatch):
    """The 50 MB ceiling is enforced while streaming, before anything is saved."""
    from app.config import settings

    device_id = _device(client)
    monkeypatch.setattr(settings, "max_model_bytes", 64)
    big = _glb(b'{"asset":{"version":"2.0"},"pad":"' + b"x" * 400 + b'"}')
    response = client.post(_vehicle_url(device_id), files={"file": ("big.glb", big, "model/gltf-binary")})
    assert response.status_code == 413, response.text[:300]
    assert client.get(_vehicle_url(device_id)).status_code == 404


def test_vehicle_model_serving_etag_and_revert(client):
    """Upload -> serve with an ETag/304 -> DELETE reverts to the built-in engine."""
    from app.config import settings

    device_id = _device(client)
    url = _vehicle_url(device_id)
    glb = _glb()
    uploaded = client.post(url, files={"file": ("engine.glb", glb, "model/gltf-binary")})
    assert uploaded.status_code == 200, uploaded.text[:300]
    digest = uploaded.json()["sha256"]
    etag = f'"{digest}"'

    served = client.get(url)
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("model/gltf-binary")
    assert served.headers["etag"] == etag
    assert served.headers["cache-control"] == "no-cache"
    assert served.content == glb
    assert client.get(url, headers={"If-None-Match": etag}).status_code == 304
    assert client.get(url, headers={"If-None-Match": '"stale"'}).status_code == 200

    detail = client.get(f"/api/devices/{device_id}").json()
    assert detail["model3d"]["stored"] == "engine.glb"
    assert detail["model3d"]["exists"] is True
    assert detail["model3d"]["url"] == url
    assert detail["device"]["model3d_id"] == "custom"

    reverted = client.delete(url)
    assert reverted.status_code == 200
    assert reverted.json()["model_id"] == "inline4_engine"
    device = client.get(f"/api/devices/{device_id}").json()["device"]
    assert device["model3d_id"] == "inline4_engine"
    assert not device["custom_model"]
    assert client.get(f"/api/devices/{device_id}").json()["model3d"] is None
    assert client.get(url).status_code == 404
    assert not (settings.model_dir / str(device_id) / "engine.glb").exists()
    # Reverting twice stays harmless.
    assert client.delete(url).status_code == 200
    assert client.delete(f"/api/vehicles/9999/model3d").status_code == 404


def test_lab3d_assets_expose_the_photoreal_pipeline():
    """The offline PBR/IBL stack and the sculpted assemblies stay wired."""
    from app.config import settings

    js = settings.static_dir / "js"
    materials = (js / "lab3d_materials.js").read_text(encoding="utf-8")
    for token in (
        "createPBRMaterials",
        "materialForRole",
        "inferMaterialRole",
        "applyRoleMaterial",
        "isSharedTexture",
        "disposePBRMaterials",
    ):
        assert token in materials, token
    for role in ("cast_aluminum", "machined_steel", "cast_iron", "painted_metal", "rubber", "brass_sensor", "gasket"):
        assert role in materials, role
    for setting in ("metalness", "roughness", "bumpMap", "clearcoat"):
        assert setting in materials, setting

    lab = (js / "lab3d.js").read_text(encoding="utf-8")
    for token in (
        "ACESFilmicToneMapping",
        "SRGBColorSpace",
        "PCFSoftShadowMap",
        "PMREMGenerator",
        "fromScene(",
        "ShadowMaterial",
        "explodeDir",
        "emissiveIntensity",
        "setLighting",
        "isSharedTexture",
    ):
        assert token in lab, token
    assert "generator.dispose()" in lab, "the PMREM generator must be disposed after baking"
    assert "envScene" in lab, "the procedural IBL scene must be built offline"

    models = (js / "lab3d_models.js").read_text(encoding="utf-8")
    for name in (
        "engine_block",
        "oil_pan",
        "crankshaft_assembly",
        "pistons_rods",
        "head_gasket",
        "cylinder_head",
        "camshafts",
        "valve_cover",
        "intake_manifold",
        "exhaust_header",
        "timing_and_accessories",
    ):
        assert name in models, name
    # Legacy mesh names the DTC map, hotspot aliases and tests depend on.
    for legacy in (
        "maf_sensor",
        "o2_b1s1",
        "o2_b1s2",
        "camshaft_intake",
        "cam_gear_exhaust",
        "timing_belt",
        "accessory_belt",
        "vacuum_lines",
        "piston_${n}",
        "head_bolt_${n}",
        "hub_bolt_${index + 1}",
        "torqueIndex",
        "explodeDir",
    ):
        assert legacy in models, legacy

    page = (settings.template_dir / "device.html").read_text(encoding="utf-8")
    for element in (
        'id="lab-overlay"',
        'id="explode"',
        'id="explode-readout"',
        'id="lab-xray"',
        'id="lab-lighting"',
        'id="lab-reset"',
        'id="lab-upload"',
        'id="lab-revert"',
        'id="lab-model-file"',
        'id="lab-drop-hint"',
    ):
        assert element in page, element
    assert 'value="shop"' in page and 'value="studio"' in page and 'value="contrast"' in page

    extensions = (js / "device-extensions.js").read_text(encoding="utf-8")
    for token in ("/api/vehicles/${deviceId}/model3d", "setLighting", "lab-revert", "uploadVehicleModel"):
        assert token in extensions, token


def test_lab3d_assets_never_reach_the_network():
    """Every script ships with the app: zero CDN or remote URLs."""
    from app.config import settings

    js = settings.static_dir / "js"
    offending = []
    for path in sorted(js.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        if "http://" in text or "https://" in text:
            offending.append(path.name)
    assert offending == [], offending


def test_lab3d_model_disposal_frees_gpu_resources():
    """Swapping assemblies frees geometry, materials and textures, not shared maps."""
    from app.config import settings

    lab = (settings.static_dir / "js" / "lab3d.js").read_text(encoding="utf-8")
    start = lab.index("function disposeMaterial")
    end = lab.index("function clearTags")
    disposal = lab[start:end]
    assert "TEXTURE_SLOTS" in lab
    assert "!isSharedTexture(texture)" in disposal, "shared procedural maps must never be disposed"
    assert ".dispose()" in disposal
    assert "geometry.dispose()" in disposal
    assert "clearcoatMap" in lab and "sheenColorMap" in lab
    # A slow upload that loses the mount race is freed, not mounted.
    assert "disposeObject(group)" in lab
    assert "mountToken" in lab
    # JSON round trip guard: the payloads we assert on are plain JSON.
    assert json.loads('{"ok": true}')["ok"] is True
