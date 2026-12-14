"""UI, manual and packaging audit regressions.

Two defects found in this pass:

* Diagnose printed "0 stored · 0 pending · 0 permanent" when no session was
  open, which reads as a clean car. It now says "Codes not read".
* The spec sheet kept the bracketed conversion from a manual line such as
  "8.5 Nm (6.3 ft-lb)", so the stored unit flipped to the secondary one. The
  first figure now wins.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.services import spec_service

ROOT = Path(__file__).resolve().parents[1]


def node(script: str) -> dict:
    """Runs one ES module expression in node and returns its JSON output."""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip())


def test_diagnose_never_turns_no_session_into_no_faults():
    script = (
        "const m = await import('./app/static/js/diagnose.js');"
        "const idle = {source: {kind: 'none'}, codes: {}};"
        "const live = {source: {kind: 'live'}, codes: {stored: [{code: 'P0101'}]}};"
        "process.stdout.write(JSON.stringify({"
        "idle: m.summaryBits(idle),"
        "live: m.summaryBits(live),"
        "idleCodes: m.codesEmptyText(idle),"
        "liveCodes: m.codesEmptyText(live)"
        "}));"
    )
    out = node(script)
    idle = " · ".join(out["idle"])
    assert "Codes not read" in idle
    assert "0 stored" not in idle
    assert "No session" in idle
    assert out["idleCodes"] == "Not read: no session was open."

    live = " · ".join(out["live"])
    assert "1 stored" in live
    assert "Codes not read" not in live
    assert out["liveCodes"] == "None reported"


def test_torque_line_keeps_the_primary_unit(client):
    device = client.post("/api/devices", json={"name": "Spec car"}).json()
    pages = [
        {
            "page_num": 42,
            "text": "Specifications\nCylinder head bolts: 8.5 Nm (6.3 ft-lb)\n",
            "section_heading": "Cylinder Head",
        }
    ]
    rows = spec_service.extract_specs_from_pages(device["id"], 1, pages)
    head = next(row for row in rows if "cylinder head" in row["spec_key"])
    assert head["spec_value"] == "8.5"
    assert head["unit"] == "Nm"
    assert head["manual_page"] == 42


def test_second_torque_line_is_still_stored(client):
    device = client.post("/api/devices", json={"name": "Spec car two"}).json()
    pages = [
        {
            "page_num": 12,
            "text": "Spark plug torque: 18 Nm (13 lb-ft)\nWheel lug nut torque: 108 Nm (80 lb-ft)\n",
            "section_heading": "Specifications",
        }
    ]
    rows = spec_service.extract_specs_from_pages(device["id"], 1, pages)
    units = {row["spec_key"]: (row["spec_value"], row["unit"]) for row in rows}
    assert units["spark plug torque"] == ("18", "Nm")
    assert units["wheel lug nut torque"] == ("108", "Nm")
    found = spec_service.lookup_spec(device["id"], "wheel lug nut")
    assert found and found[0]["manual_page"] == 12
    assert found[0]["unit"] == "Nm"


def test_spec_lookup_is_empty_when_nothing_matches(client):
    device = client.post("/api/devices", json={"name": "Empty spec car"}).json()
    assert spec_service.lookup_spec(device["id"], "turbocharger wastegate") == []


def test_app_serves_with_no_adapter_and_no_ai(client):
    assert client.get("/").status_code == 200
    devices = client.get("/api/devices")
    assert devices.status_code == 200
    device = client.post("/api/devices", json={"name": "No adapter car"}).json()
    bay = client.get(f"/api/devices/{device['id']}/bay").json()
    assert bay["source"] == "none"
    assert bay["adapter"]["state"] == "disconnected"
    # Every live value is absent rather than a zero.
    assert all(row["value"] is None for row in bay["pids"])
    diagnostics = client.get(f"/api/devices/{device['id']}/diagnostics")
    assert diagnostics.status_code == 200
