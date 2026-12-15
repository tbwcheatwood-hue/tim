"""Device library, branding, and the seeded sample vehicle."""

from scripts.seed_demo import seed_demo


def test_branding_and_library(client):
    home = client.get("/")
    assert home.status_code == 200
    assert "Telemetry and Interface Module (T.I.M.)" in home.text
    manifest = client.get("/static/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.json()["short_name"] == "T.I.M."
    created = client.post("/api/devices", json={"name": "Sink", "kind": "home"})
    assert created.status_code == 200
    device = created.json()
    assert device["model3d_id"] == "home_plumbing_hvac"
    page = client.get(f"/devices/{device['id']}")
    assert page.status_code == 200
    assert "Parts &amp; Diagrams" in page.text
    assert "Diagnostics" in page.text
    assert "Launch T.I.M. HUD" not in page.text
    viewer = client.get(f"/viewer/{device['id']}")
    assert viewer.status_code == 200
    settings = client.get("/settings")
    assert settings.status_code == 200
    assert "Telemetry and Interface Module (T.I.M.)" in settings.text


def test_seed_showcase_binds_head_bolts(client):
    info = seed_demo()
    device = client.get(f"/api/devices/{info['device_id']}").json()
    assert device["manuals"]
    assert device["manuals"][0]["file_missing"] is False
    assert any(spec["value"] == "63" and spec["verified"] for spec in device["specs"])
    assert device["figures"] == []
    health = client.get("/api/health")
    assert health.json()["name"] == "Telemetry and Interface Module (T.I.M.)"
