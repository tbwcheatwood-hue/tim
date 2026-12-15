"""Domain routers keep every old route and the app imports with no GUI libraries."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from app.main import app
from app.routers import CORE_MODULES, _router_module_names

ROOT = Path(__file__).resolve().parents[1]

EXPECTED_ROUTES = {
    ("GET", "/"),
    ("GET", "/devices/{device_id}"),
    ("GET", "/devices/{device_id}/hud"),
    ("GET", "/viewer/{device_id}"),
    ("GET", "/settings"),
    ("GET", "/api/backup"),
    ("POST", "/api/backup/restore"),
    ("GET", "/api/health"),
    ("GET", "/api/features"),
    ("GET", "/api/settings"),
    ("PUT", "/api/settings"),
    ("GET", "/api/dtc"),
    ("GET", "/api/dtc/{code}"),
    ("GET", "/api/telemetry/scenarios"),
    ("POST", "/api/demo/seed"),
    ("GET", "/api/devices"),
    ("POST", "/api/devices"),
    ("GET", "/api/devices/{device_id}"),
    ("PATCH", "/api/devices/{device_id}"),
    ("DELETE", "/api/devices/{device_id}"),
    ("GET", "/api/devices/{device_id}/vehicle"),
    ("PUT", "/api/devices/{device_id}/vehicle"),
    ("GET", "/api/devices/{device_id}/manuals"),
    ("POST", "/api/devices/{device_id}/manuals"),
    ("GET", "/api/manuals/{manual_id}/file"),
    ("GET", "/api/devices/{device_id}/specs"),
    ("POST", "/api/devices/{device_id}/specs/extract"),
    ("POST", "/api/specs/{spec_id}/verify"),
    ("POST", "/api/devices/{device_id}/query"),
    ("POST", "/api/devices/{device_id}/maintenance"),
    ("GET", "/api/devices/{device_id}/figures"),
    ("POST", "/api/devices/{device_id}/figures"),
    ("GET", "/api/figures/{figure_id}"),
    ("PATCH", "/api/figures/{figure_id}"),
    ("DELETE", "/api/figures/{figure_id}"),
    ("GET", "/api/devices/{device_id}/pages/suggest"),
    ("GET", "/api/devices/{device_id}/legend"),
    ("GET", "/api/devices/{device_id}/manual-match"),
    ("POST", "/api/manuals/{manual_id}/relink"),
    ("DELETE", "/api/manuals/{manual_id}"),
    ("GET", "/api/devices/{device_id}/models3d/{filename}"),
    ("POST", "/api/devices/{device_id}/telemetry/start"),
    ("POST", "/api/devices/{device_id}/telemetry/stop"),
    ("GET", "/api/devices/{device_id}/telemetry/state"),
    ("POST", "/api/devices/{device_id}/telemetry/scenario"),
    ("POST", "/api/devices/{device_id}/telemetry/clear"),
    ("POST", "/api/devices/{device_id}/telemetry/snapshot"),
    ("GET", "/api/devices/{device_id}/telemetry/snapshots"),
    ("GET", "/api/devices/{device_id}/telemetry/sessions"),
    ("POST", "/api/devices/{device_id}/voice/transcribe"),
    ("POST", "/api/devices/{device_id}/voice/command"),
    ("GET", "/api/devices/{device_id}/voice/log"),
    ("GET", "/api/voice/audio/{audit_id}"),
    ("GET", "/api/voice/host"),
    ("POST", "/api/voice/host"),
    ("GET", "/sw.js"),
}


def _iter_routes(routes):
    """Walk included routers, which newer FastAPI versions keep wrapped."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _iter_routes(inner.routes)
        else:
            yield route


def _http_routes() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for route in _iter_routes(app.routes):
        methods = getattr(route, "methods", None)
        path = getattr(route, "path", None)
        if not methods or not path:
            continue
        for method in methods:
            found.add((method, path))
    return found


def test_router_modules_are_split_by_domain():
    for name in ("vehicles", "diagnostics", "manuals", "diagrams", "ws", "settings", "pages"):
        module = __import__(f"app.routers.{name}", fromlist=["router"])
        assert hasattr(module, "router")
    names = _router_module_names()
    for name in CORE_MODULES:
        assert name in names


def test_every_original_route_is_still_registered():
    found = _http_routes()
    missing = EXPECTED_ROUTES - found
    assert not missing, f"routes missing after router split: {sorted(missing)}"
    websocket_paths = [
        getattr(route, "path", "")
        for route in _iter_routes(app.routes)
        if type(route).__name__ == "APIWebSocketRoute" or getattr(route, "path", "") == "/ws/garage/{device_id}"
    ]
    assert "/ws/garage/{device_id}" in websocket_paths


def test_main_reexports_compatibility_names():
    import app.main as main_module

    for name in ("ingest_pdf", "extract_pages", "manual_path", "templates", "CAPTION_WORDS", "_device_or_404"):
        assert hasattr(main_module, name), name
    assert main_module.templates is not None


def test_pages_and_legacy_redirects_through_routers(client):
    device = client.post("/api/devices", json={"name": "Router car", "kind": "vehicle"}).json()
    assert client.get("/").status_code == 200
    page = client.get(f"/devices/{device['id']}")
    assert page.status_code == 200
    assert "Parts &amp; Diagrams" in page.text
    legacy = client.get(f"/devices/{device['id']}?hud=1", follow_redirects=False)
    assert legacy.status_code == 307
    assert legacy.headers["location"] == f"/devices/{device['id']}"
    assert client.get(f"/devices/{device['id']}/hud", follow_redirects=False).status_code == 307
    viewer = client.get(f"/viewer/{device['id']}")
    assert viewer.status_code == 200
    settings_page = client.get("/settings")
    assert settings_page.status_code == 200
    assert 'id="backup-download"' in settings_page.text
    assert client.get("/api/health").json()["ok"] is True
    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert "javascript" in sw.headers["content-type"]
    assert client.get("/static/js/parts-diagrams.js").status_code == 200


def test_main_runs_without_gui_libraries(tmp_path):
    code = """
import sys
from importlib.abc import MetaPathFinder

BLOCKED = {"PySide6", "gi", "tkinter", "PyQt5", "PyQt6"}

class BlockGui(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in BLOCKED:
            raise ImportError("blocked GUI module: " + fullname)
        return None

sys.meta_path.insert(0, BlockGui())

import app.main
assert "app.desktop" not in sys.modules, "app.main imported the desktop shell"
import app.desktop
from fastapi.testclient import TestClient

with TestClient(app.main.app) as client:
    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200
print("headless ok")
"""
    env = os.environ.copy()
    env["TIM_DATA_DIR"] = str(tmp_path / "data")
    env["TIM_LLM_BASE_URL"] = "http://127.0.0.1:9"
    env["TIM_OLLAMA_URL"] = "http://127.0.0.1:9"
    env["TIM_LLM_TIMEOUT"] = "0.2"
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "headless ok" in done.stdout


def test_manual_upload_still_calls_patchable_main_helper(client):
    """The upload route resolves ingest_pdf from app.main at call time."""
    import app.main as main_module

    device = client.post("/api/devices", json={"name": "Patch car", "kind": "vehicle"}).json()
    called = {}
    real = main_module.ingest_pdf

    def fake_ingest(device_id, filename, data):
        called["device_id"] = device_id
        called["filename"] = filename
        return real(device_id, filename, data)

    main_module.ingest_pdf = fake_ingest
    try:
        import io

        from fpdf import FPDF

        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.multi_cell(0, 8, "Cylinder head bolt torque: 63 Nm.")
        response = client.post(
            f"/api/devices/{device['id']}/manuals",
            files={"file": ("crv.pdf", bytes(pdf.output()), "application/pdf")},
        )
    finally:
        main_module.ingest_pdf = real
    assert response.status_code == 200, response.text
    assert called["device_id"] == device["id"]
    assert called["filename"] == "crv.pdf"
