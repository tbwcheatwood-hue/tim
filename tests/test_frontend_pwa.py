"""Frontend upgrade checks: pins, live graphs, manual deep links, offline PWA."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient
from fpdf import FPDF

from app import db

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "app" / "static" / "js"
SW = ROOT / "app" / "static" / "sw.js"


def _pdf(pages: list[str]) -> bytes:
    pdf = FPDF()
    for text in pages:
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.multi_cell(0, 8, text)
    return bytes(pdf.output())


def _device(client) -> int:
    response = client.post(
        "/api/devices",
        json={"name": "1998 Honda CR-V", "kind": "vehicle", "year": 1998, "make": "Honda", "model": "CR-V"},
    )
    assert response.status_code == 200
    return response.json()["id"]


def test_device_page_has_pin_and_chart_controls(client):
    device_id = _device(client)
    page = client.get(f"/devices/{device_id}")
    assert page.status_code == 200
    text = page.text
    for element_id in (
        "pin-layer",
        "pin-form",
        "pin-place",
        "pin-note",
        "annotation-list",
        "chart-toggles",
        "telemetry-chart",
        "record-start",
        "record-stop",
        "record-note",
        "recording-select",
        "replay-speed",
        "replay-start",
        "replay-scrub",
        "recording-chart",
        "replay-note",
    ):
        assert f'id="{element_id}"' in text, element_id
    # Existing controls and labels stay in place.
    assert 'id="spec-list"' in text
    assert "Verified specs" in text
    assert 'id="legend-suggestions"' in text


def test_viewer_page_has_manual_search_and_deep_link_script(client):
    device_id = _device(client)
    uploaded = client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": ("crv.pdf", _pdf(["Cylinder head bolt torque: 63 Nm."]), "application/pdf")},
    )
    assert uploaded.status_code == 200
    page = client.get(f"/viewer/{device_id}")
    assert page.status_code == 200
    assert 'id="manual-search-form"' in page.text
    assert 'id="manual-search-results"' in page.text
    assert "searchManual" in page.text
    assert "highlight" in page.text


def test_js_files_reference_the_new_contracts():
    parts = (JS / "parts-diagrams.js").read_text(encoding="utf-8")
    assert "/annotations`" in parts
    assert 'method: "DELETE"' in parts
    assert "loadAnnotations" in parts
    assert "startPinPlacement" in parts

    viewer = (JS / "diagram-viewer.js").read_text(encoding="utf-8")
    assert "drawAnnotations" in viewer
    assert "pinLayer" in viewer
    assert "onPinPlaced" in viewer
    assert "placing-pin" in viewer

    diagnostics = (JS / "diagnostics.js").read_text(encoding="utf-8")
    for snippet in (
        "CHART_SERIES",
        "drawMultiChart",
        "telemetry-chart",
        "/telemetry/record/start",
        "/telemetry/record/stop",
        "/telemetry/recordings",
        "/telemetry/replay",
        "/api/recordings/",
        "replayScrub",
    ):
        assert snippet in diagnostics, snippet

    manual = (JS / "manual-pane.js").read_text(encoding="utf-8")
    assert "export async function searchManual" in manual
    assert "/api/devices/${deviceId}/search" in manual
    assert "highlight-flash" in manual
    assert "highlightTerms" in manual


def test_js_files_parse_with_node_when_available():
    node = shutil.which("node")
    if not node:
        return
    for name in ("parts-diagrams.js", "diagnostics.js", "diagram-viewer.js", "manual-pane.js", "workspace.js"):
        source = (JS / name).read_bytes()
        assert source
    for name in ("parts-diagrams.js", "diagnostics.js", "diagram-viewer.js", "manual-pane.js"):
        # node --input-type=module --check reads the ES module from stdin as bytes.
        done = subprocess.run(
            [node, "--input-type=module", "--check"],
            input=(JS / name).read_bytes(),
            capture_output=True,
            timeout=30,
        )
        assert done.returncode == 0, f"{name}: {done.stderr.decode('utf-8', 'replace')}"


def test_service_worker_is_offline_first_v3():
    source = SW.read_text(encoding="utf-8")
    assert 'VERSION = "tim-v3"' in source
    assert "RUNTIME_CACHE" in source
    assert "caches.delete" in source
    assert "staleWhileRevalidate" in source
    assert "networkFirst" in source
    assert "event.waitUntil(refresh" in source
    assert "/api/backup" in source
    assert "/api/health" in source
    assert "/ws" in source
    assert "/static/js/manual-pane.js" in source
    # Old cache names are cleaned up on activate, not kept forever.
    assert 'key.startsWith("tim-")' in source
    assert "request.method !== \"GET\"" in source
    # Saved-data changes drop the cached copies so offline pages do not show stale data.
    assert "clearRuntimeCache" in source


def test_css_has_pin_chart_and_highlight_styles():
    css = (ROOT / "app" / "static" / "css" / "style.css").read_text(encoding="utf-8")
    for snippet in (".pin-layer", ".pin-dot", ".telemetry-chart", ".chart-toggle", ".scrub-label", ".highlight-flash", ".search-result-snippet mark"):
        assert snippet in css, snippet


def test_figure_annotation_helper_does_not_break_figure_api(client):
    device_id = _device(client)
    from app.services.manual_service import ingest_pdf

    manual = ingest_pdf(device_id, "crv.pdf", _pdf(["Figure 6-12 cylinder head bolts"]))
    figure = client.post(
        f"/api/devices/{device_id}/figures",
        json={"manual_id": manual["id"], "title": "Cylinder head", "page_index": 0},
    )
    assert figure.status_code == 200
    assert client.get(f"/api/devices/{device_id}/figures").json()[0]["title"] == "Cylinder head"
    assert db.get_figure(figure.json()["id"])["manual_id"] == manual["id"]
