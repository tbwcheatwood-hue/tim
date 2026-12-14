"""Telemetry and Interface Module (T.I.M.) smoke check."""

from __future__ import annotations

import os
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["TIM_DATA_DIR"] = tempfile.mkdtemp(prefix="tim-smoke-")
os.environ["TIM_LLM_BASE_URL"] = "http://127.0.0.1:9"
os.environ["TIM_OLLAMA_URL"] = "http://127.0.0.1:9"
os.environ["TIM_LLM_TIMEOUT"] = "0.2"

from fastapi.testclient import TestClient

from app.main import app

REQUIRED = [
    "/static/manifest.webmanifest",
    "/static/css/style.css",
    "/static/js/lab3d.js",
    "/static/js/lab3d_models.js",
    "/static/js/lab3d_materials.js",
    "/static/js/device-extensions.js",
    "/static/js/manual-pane.js",
    "/static/vendor/three/three.module.min.js",
    "/static/vendor/three/OrbitControls.js",
    "/static/vendor/three/GLTFLoader.js",
    "/static/vendor/three/BufferGeometryUtils.js",
    "/static/vendor/pdfjs/pdf.min.mjs",
    "/static/vendor/pdfjs/pdf.worker.min.mjs",
    "/static/icons/icon-192.png",
    "/sw.js",
]


def _pdf() -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    for line in ("Cylinder Head", "Cylinder head bolt torque: 63 Nm.", "Engine oil capacity: 3.8 L."):
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(0, 8, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def _glb() -> bytes:
    """Minimal binary glTF: magic, version 2, one JSON chunk."""
    payload = b'{"asset":{"version":"2.0"},"scenes":[{"nodes":[]}]}'
    payload += b" " * ((4 - len(payload) % 4) % 4)
    header = b"glTF" + struct.pack("<II", 2, 12 + 8 + len(payload))
    return header + struct.pack("<II", len(payload), 0x4E4F534A) + payload


def _json(client, method: str, path: str, **kwargs):
    response = client.request(method, path, **kwargs)
    assert response.status_code == 200, f"{method} {path} -> {response.status_code}: {response.text[:200]}"
    body = response.json()
    assert body is not None, f"{method} {path} returned no JSON"
    return body


def main() -> None:
    with TestClient(app) as client:
        home = client.get("/")
        assert home.status_code == 200, home.status_code
        assert "Telemetry and Interface Module (T.I.M.)" in home.text
        manifest = client.get("/static/manifest.webmanifest")
        assert manifest.status_code == 200
        body = manifest.json()
        assert body["name"] == "Telemetry and Interface Module (T.I.M.)"
        assert body["short_name"] == "T.I.M."
        for path in REQUIRED:
            response = client.get(path)
            assert response.status_code == 200, path

        created = client.post("/api/devices", json={"name": "smoke", "kind": "vehicle", "year": 1998, "make": "Honda", "model": "CR-V"})
        assert created.status_code == 200
        device_id = created.json()["id"]
        page = client.get(f"/devices/{device_id}")
        assert page.status_code == 200
        assert "Launch T.I.M. HUD" in page.text
        assert 'id="lab-overlay"' in page.text
        assert 'id="lab-lighting"' in page.text

        # 3D assembly: upload, serve with a media type, delete and revert.
        model_url = f"/api/vehicles/{device_id}/model3d"
        assert client.get(model_url).status_code == 404
        stored = client.post(model_url, files={"file": ("engine.glb", _glb(), "model/gltf-binary")})
        assert stored.status_code == 200, stored.text[:200]
        assert stored.json()["model_id"] == "custom"
        assert len(stored.json()["sha256"]) == 64
        served = client.get(model_url)
        assert served.status_code == 200
        assert served.headers["content-type"].startswith("model/gltf-binary")
        assert served.headers.get("etag"), served.headers
        assert client.get(f"/api/devices/{device_id}").json()["model3d"]["stored"] == "engine.glb"
        assert client.get(model_url, headers={"If-None-Match": served.headers["etag"]}).status_code == 304
        assert client.delete(model_url).json()["model_id"] == "inline4_engine"
        assert client.get(model_url).status_code == 404
        assert client.get(f"/api/devices/{device_id}").json()["device"]["model3d_id"] == "inline4_engine"

        with client.websocket_connect(f"/ws/garage/{device_id}") as socket:
            snapshot = socket.receive_json()
            assert snapshot["type"] == "garage_state", snapshot.get("type")
            assert snapshot["device_id"] == device_id
            started = client.post(
                f"/api/devices/{device_id}/telemetry/start",
                json={"mode": "simulator", "scenario": "healthy_idle"},
            )
            assert started.status_code == 200
            kinds = set()
            for _ in range(12):
                kinds.add(socket.receive_json()["type"])
            assert "telemetry_tick" in kinds, kinds

        # HIL scenarios and telemetry recording.
        assert _json(client, "GET", "/api/obd/sim/scenarios")
        assert _json(client, "POST", "/api/obd/sim/scenario", json={"scenario": "vacuum_leak", "device_id": device_id})
        assert _json(client, "POST", f"/api/devices/{device_id}/telemetry/record/start", json={"notes": "smoke"})["recording"] is True
        assert _json(client, "GET", f"/api/devices/{device_id}/telemetry/record/status")["recording"] is True
        assert _json(client, "POST", f"/api/devices/{device_id}/telemetry/record/stop")["recording"] is False
        assert _json(client, "GET", f"/api/devices/{device_id}/telemetry/recordings")
        assert _json(client, "GET", f"/api/devices/{device_id}/telemetry/state")["running"] is True
        assert _json(client, "GET", f"/api/devices/{device_id}/telemetry/anomalies")
        assert _json(client, "GET", f"/api/devices/{device_id}/telemetry/events")
        assert _json(client, "POST", f"/api/devices/{device_id}/telemetry/replay/control", json={"action": "stop"})

        # Manuals: FTS search, spec sheet, pins, reindex.
        upload = client.post(
            f"/api/devices/{device_id}/manuals",
            files={"file": ("service.pdf", _pdf(), "application/pdf")},
        )
        assert upload.status_code == 200, upload.text[:200]
        manual_id = upload.json()["id"]
        hits = _json(client, "GET", f"/api/devices/{device_id}/search", params={"q": "cylinder head torque"})["results"]
        assert hits, "FTS search returned no hits"
        assert hits[0]["deep_link"].startswith(f"/viewer/{device_id}?")
        sheet = _json(client, "GET", f"/api/devices/{device_id}/spec-sheet")["specs"]
        assert sheet, "spec sheet is empty"
        assert any(row["spec_value"] == "63" for row in sheet)
        assert _json(client, "GET", f"/api/devices/{device_id}/spec-lookup", params={"q": "cylinder"})
        pin = _json(client, "POST", f"/api/devices/{device_id}/pins", json={"manual_id": manual_id, "page_num": 1, "label": "head"})
        assert _json(client, "GET", f"/api/devices/{device_id}/pins")["pins"]
        assert _json(client, "DELETE", f"/api/manual-pins/{pin['id']}")["ok"] is True
        assert _json(client, "POST", f"/api/devices/{device_id}/manuals/reindex")["manuals"] == 1
        viewer = client.get(f"/viewer/{device_id}", params={"manual": manual_id, "page": 1, "q": "torque"})
        assert viewer.status_code == 200
        assert "torque" in viewer.text

        # Ledger, intervals, diagnostic tree, local LLM health.
        ledger = _json(
            client,
            "POST",
            f"/api/devices/{device_id}/maintenance/entries",
            json={"work_performed": "oil change", "mileage": 120000, "category": "engine", "cost": 40.0},
        )
        entry_id = ledger["entry"]["id"]
        assert _json(client, "GET", f"/api/devices/{device_id}/maintenance")["totals"]["count"] == 1
        assert _json(client, "PATCH", f"/api/maintenance/{entry_id}", json={"cost": 45.0})["cost"] == 45.0
        intervals = _json(
            client,
            "POST",
            f"/api/devices/{device_id}/intervals",
            json={"task_name": "oil change", "interval_miles": 5000, "last_mileage": 100000},
        )
        assert intervals["intervals"][0]["status"] == "overdue"
        assert _json(client, "GET", f"/api/devices/{device_id}/intervals")
        tree = _json(client, "POST", f"/api/devices/{device_id}/diagnostic/tree", json={"code": "P0171"})
        assert tree["step"]["step_id"]
        assert _json(client, "POST", f"/api/devices/{device_id}/diagnostic/tree/advance", json={"action": "next"})
        assert _json(client, "GET", f"/api/devices/{device_id}/diagnostic/tree")["code"] == "P0171"
        assert _json(client, "DELETE", f"/api/devices/{device_id}/diagnostic/tree")["status"] == "stopped"
        health = _json(client, "POST", "/api/llm/health")
        assert health["endpoints"], health
        assert _json(client, "GET", "/api/llm/endpoints")["endpoints"]

    print("smoke ok")


if __name__ == "__main__":
    main()
