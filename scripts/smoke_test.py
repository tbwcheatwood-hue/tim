"""Telemetry and Interface Module (T.I.M.) smoke check."""

from __future__ import annotations

import os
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
    "/static/js/workspace.js",
    "/static/js/parts-diagrams.js",
    "/static/js/diagram-viewer.js",
    "/static/js/diagnostics.js",
    "/static/vendor/pdfjs/pdf.min.mjs",
    "/static/vendor/pdfjs/pdf.worker.min.mjs",
    "/static/icons/icon-192.png",
    "/sw.js",
]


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
        assert "Parts &amp; Diagrams" in page.text
        assert "Launch T.I.M. HUD" not in page.text
        with client.websocket_connect(f"/ws/garage/{device_id}") as socket:
            started = client.post(
                f"/api/devices/{device_id}/telemetry/start",
                json={"mode": "simulator", "scenario": "healthy_idle"},
            )
            assert started.status_code == 200
            message = socket.receive_json()
            assert message["type"] in {"telemetry_tick", "dtc_alert", "voice_state"}
    print("smoke ok")


if __name__ == "__main__":
    main()
