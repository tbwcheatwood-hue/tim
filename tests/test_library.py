"""Device library, branding, ledger, intervals, trees, and the seeded showcase."""

import time

from app.config import settings
from scripts.seed_demo import seed_demo


def test_branding_and_library(client):
    home = client.get("/")
    assert home.status_code == 200
    assert "Telemetry and Interface Module (T.I.M.)" in home.text
    manifest = client.get("/static/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.json()["short_name"] == "T.I.M."
    assert manifest.json()["display"] == "standalone"
    created = client.post("/api/devices", json={"name": "Sink", "kind": "home"})
    assert created.status_code == 200
    device = created.json()
    assert device["model3d_id"] == "home_plumbing_hvac"
    page = client.get(f"/devices/{device['id']}")
    assert page.status_code == 200
    assert "Launch T.I.M. HUD" in page.text
    assert 'id="scope"' in page.text
    assert 'id="hud-overlay"' in page.text
    viewer = client.get(f"/viewer/{device['id']}")
    assert viewer.status_code == 200
    settings = client.get("/settings")
    assert settings.status_code == 200
    assert "Telemetry and Interface Module (T.I.M.)" in settings.text
    assert "llm_endpoints" in settings.text
    assert "voice_mode" in settings.text


def test_seed_showcase_binds_head_bolts(client):
    info = seed_demo()
    part = client.get(f"/api/devices/{info['device_id']}/parts/cylinder_head").json()
    assert part["hotspot"]["manual_page"] == 42
    assert any(spec["value"] == "63" and spec["verified"] for spec in part["specs"])
    health = client.get("/api/health")
    assert health.json()["name"] == "Telemetry and Interface Module (T.I.M.)"


def _device(client, name="Ledger") -> int:
    response = client.post("/api/devices", json={"name": name, "kind": "vehicle"})
    assert response.status_code == 200
    return response.json()["id"]


def test_maintenance_ledger_crud_and_photo(client):
    device_id = _device(client)
    created = client.post(
        f"/api/devices/{device_id}/maintenance/entries",
        json={
            "work_performed": "Oil and filter change",
            "mileage": 120000,
            "category": "engine",
            "parts": ["5W-30 oil", "oil filter"],
            "cost": 42.5,
            "service_date": "2026-05-02",
            "notes": "Drain plug torque checked",
        },
    )
    assert created.status_code == 200
    entry = created.json()["entry"]
    assert entry["parts"] == ["5W-30 oil", "oil filter"]
    assert entry["mileage"] == 120000
    assert created.json()["ledger"]["totals"]["cost"] == 42.5

    patched = client.patch(f"/api/maintenance/{entry['id']}", json={"mileage": 121500, "cost": 55.0})
    assert patched.status_code == 200
    assert patched.json()["mileage"] == 121500

    photo = client.post(
        f"/api/devices/{device_id}/maintenance/{entry['id']}/photo",
        files={"file": ("pan.jpg", b"\xff\xd8\xff\xe0fake-jpeg", "image/jpeg")},
    )
    assert photo.status_code == 200
    path = photo.json()["photo_path"]
    assert path.startswith("photos/")
    served = client.get(f"/api/devices/{device_id}/photos/{path.split('/')[-1]}")
    assert served.status_code == 200
    assert served.content[:2] == b"\xff\xd8"

    listed = client.get(f"/api/devices/{device_id}/maintenance").json()
    assert listed["totals"]["count"] == 1
    assert listed["totals"]["by_category"] == {"engine": 1}
    assert listed["last_mileage"] == 121500

    deleted = client.delete(f"/api/maintenance/{entry['id']}")
    assert deleted.status_code == 200
    assert client.get(f"/api/devices/{device_id}/maintenance").json()["totals"]["count"] == 0
    assert client.delete(f"/api/maintenance/{entry['id']}").status_code == 404


def test_service_intervals_report_overdue_and_due_soon(client):
    device_id = _device(client, "Intervals")
    overdue = client.post(
        f"/api/devices/{device_id}/intervals",
        json={
            "task_name": "oil change",
            "interval_miles": 5000,
            "interval_days": 180,
            "last_mileage": 100000,
            "last_date": "2025-01-01",
        },
    )
    assert overdue.status_code == 200
    assert overdue.json()["intervals"][0]["status"] == "overdue"

    soon = client.post(
        f"/api/devices/{device_id}/intervals",
        json={"task_name": "coolant", "interval_miles": 30000, "last_mileage": 100000},
    )
    assert soon.status_code == 200
    listed = client.get(f"/api/devices/{device_id}/intervals", params={"mileage": 118000}).json()["intervals"]
    by_name = {item["task_name"]: item for item in listed}
    assert by_name["oil change"]["status"] == "overdue"
    assert by_name["oil change"]["remaining_miles"] == -13000
    assert by_name["oil change"]["due_mileage"] == 105000
    assert by_name["coolant"]["status"] == "ok"
    due_soon = client.get(f"/api/devices/{device_id}/intervals", params={"mileage": 129800}).json()["intervals"]
    assert {item["task_name"]: item["status"] for item in due_soon}["coolant"] == "due_soon"

    interval_id = by_name["oil change"]["id"]
    patched = client.patch(f"/api/intervals/{interval_id}", json={"interval_miles": 4000})
    assert patched.status_code == 200
    assert client.delete(f"/api/intervals/{interval_id}").status_code == 200
    assert client.delete(f"/api/intervals/{interval_id}").status_code == 404


def test_diagnostic_tree_http_flow(client):
    device_id = _device(client, "Trees")
    opened = client.post(f"/api/devices/{device_id}/diagnostic/tree", json={"code": "P0171"})
    assert opened.status_code == 200
    payload = opened.json()
    assert payload["code"] == "P0171"
    assert payload["total"] >= 3
    step = payload["step"]
    assert {"step_id", "title", "instruction", "expected_pid_check", "torque_spec", "manual_page", "part_3d_id"} <= set(step)
    assert payload["evaluated"]["pid"] is not None

    failed = client.post(f"/api/devices/{device_id}/diagnostic/tree/advance", json={"action": "fail"})
    assert failed.status_code == 200
    assert failed.json()["step"]["step_id"] == step["next_on_fail"]
    back = client.post(f"/api/devices/{device_id}/diagnostic/tree/advance", json={"action": "prev"})
    assert back.status_code == 200
    assert back.json()["index"] == 1
    assert back.json()["step_index"] == 0

    assert client.post(f"/api/devices/{device_id}/diagnostic/tree/advance", json={"action": "sideways"}).status_code == 400
    assert client.post(f"/api/devices/{device_id}/diagnostic/tree", json={"code": "P9999"}).status_code == 400
    stopped = client.delete(f"/api/devices/{device_id}/diagnostic/tree")
    assert stopped.status_code == 200
    assert stopped.json()["status"] == "stopped"
    assert client.delete(f"/api/devices/{device_id}/diagnostic/tree").status_code == 404
    assert client.get(f"/api/devices/{device_id}/diagnostic/tree").json()["active"] is False


def test_simulator_scenario_endpoint(client):
    device_id = _device(client, "Sim")
    started = client.post(f"/api/obd/sim/scenario", json={"scenario": "o2_sensor_dead", "device_id": device_id})
    assert started.status_code == 200
    assert started.json()["scenario"] == "o2_sensor_dead"
    assert started.json()["state"]["running"] is True
    switched = client.post(f"/api/obd/sim/scenario", json={"scenario": "adapter_drop", "device_id": device_id})
    assert switched.status_code == 200
    assert switched.json()["state"]["scenario"] == "adapter_drop"
    assert client.post("/api/obd/sim/scenario", json={"scenario": "nope", "device_id": device_id}).status_code == 400
    scenarios = client.get("/api/obd/sim/scenarios").json()
    assert {item["id"] for item in scenarios} >= {"normal", "vacuum_leak", "adapter_drop"}


def test_llm_health_degrades_without_a_model(client):
    health = client.post("/api/llm/health")
    assert health.status_code == 200
    body = health.json()
    assert isinstance(body["endpoints"], list)
    assert body["endpoints"]
    assert all("ok" in endpoint for endpoint in body["endpoints"])
    assert all(endpoint["ok"] is False for endpoint in body["endpoints"])
    listed = client.get("/api/llm/endpoints")
    assert listed.status_code == 200
    assert listed.json()["endpoints"]
    asked = client.post("/api/devices/1/ask-tools", json={"question": "what is the torque?"})
    assert asked.status_code in {200, 404}


# ---------------------------------------------- upload and input hardening ----


def test_upload_paths_are_contained_and_typed(client, monkeypatch):
    device_id = _device(client, "Uploads")
    models = settings.model_dir / str(device_id)

    # A path inside the upload name is stripped: the file lands in the device folder.
    model = client.post(
        f"/api/devices/{device_id}/models3d",
        files={"file": ("../../../escape.glb", b"glTF", "model/gltf-binary")},
    )
    assert model.status_code == 200
    assert model.json()["filename"] == "escape.glb"
    assert client.get(model.json()["url"]).status_code == 200
    assert {path.parent for path in models.iterdir()} == {models}
    assert not (settings.root / "escape.glb").exists()

    wrong_type = client.post(
        f"/api/devices/{device_id}/models3d",
        files={"file": ("assembly.obj", b"v 0 0 0", "text/plain")},
    )
    assert wrong_type.status_code == 400
    assert client.get(f"/api/devices/{device_id}/models3d/missing.glb").status_code == 404
    assert client.get(f"/api/devices/{device_id}/models3d/..%2F..%2Ftim.db").status_code == 404

    entry = client.post(
        f"/api/devices/{device_id}/maintenance/entries", json={"work_performed": "pad slap"}
    ).json()["entry"]
    photo_url = f"/api/devices/{device_id}/maintenance/{entry['id']}/photo"
    svg = client.post(photo_url, files={"file": ("trace.svg", b"<svg onload=alert(1)>" * 4, "image/svg+xml")})
    assert svg.status_code == 400
    html = client.post(photo_url, files={"file": ("trace.html", b"<script>alert(1)</script>", "text/html")})
    assert html.status_code == 400
    assert client.get(f"/api/devices/{device_id}/photos/trace.svg").status_code == 404
    assert client.get(f"/api/devices/{device_id}/photos/..%2F..%2Ftim.db").status_code == 404

    photo = client.post(photo_url, files={"file": ("pad.jpg", b"\xff\xd8\xff\xe0img", "image/jpeg")})
    assert photo.status_code == 200
    photos = settings.data_dir / "photos" / str(device_id)
    assert {path.parent for path in photos.iterdir()} == {photos}
    name = photo.json()["photo_path"].split("/")[-1]
    assert client.get(f"/api/devices/{device_id}/photos/{name}").status_code == 200

    # Size ceilings answer 413, not a 500 from a half-written file.
    monkeypatch.setattr(settings, "max_photo_bytes", 64, raising=False)
    oversize = client.post(photo_url, files={"file": ("big.jpg", b"\xff\xd8" + b"0" * 4096, "image/jpeg")})
    assert oversize.status_code == 413
    monkeypatch.setattr(settings, "max_pdf_bytes", 64, raising=False)
    big_pdf = client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": ("big.pdf", b"%PDF-1.4" + b"0" * 4096, "application/pdf")},
    )
    assert big_pdf.status_code == 413


def test_offline_llm_and_bad_input_answer_without_hanging(client):
    device_id = _device(client, "Validation")
    started = time.perf_counter()
    asked = client.post(f"/api/devices/{device_id}/ask-tools", json={"question": "what is the oil capacity?"})
    elapsed = time.perf_counter() - started
    assert asked.status_code == 200
    assert asked.json()["degraded"] is True
    assert asked.json()["text"] is None
    assert elapsed < 15, "an unreachable model must degrade quickly, not hang"

    assert client.get("/api/devices/999999/specs").status_code == 404
    assert client.get("/api/manuals/999999/file").status_code == 404
    assert client.post(f"/api/devices/{device_id}/query", json={"question": "x" * 2500}).status_code == 422
    assert client.post(f"/api/devices/{device_id}/voice/command", json={"text": "   "}).status_code == 400
    assert client.post(
        f"/api/devices/{device_id}/telemetry/start", json={"mode": "simulator", "scenario": "nope"}
    ).status_code == 400
    assert client.post(
        f"/api/devices/{device_id}/maintenance/entries", json={"work_performed": ""}
    ).status_code == 400
    assert client.put("/api/settings", json={"llm_endpoints": "not json"}).status_code == 400
    assert client.put("/api/settings", json={"voice_mode": "shout"}).status_code == 400
    unknown = client.get("/api/dtc/P9999")
    assert unknown.status_code == 200
    assert unknown.json()["known"] is False
