"""Device library, branding, and the seeded showcase."""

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
    assert "Launch T.I.M. HUD" in page.text
    viewer = client.get(f"/viewer/{device['id']}")
    assert viewer.status_code == 200
    settings = client.get("/settings")
    assert settings.status_code == 200
    assert "Telemetry and Interface Module (T.I.M.)" in settings.text


def test_seed_showcase_binds_head_bolts(client):
    info = seed_demo()
    part = client.get(f"/api/devices/{info['device_id']}/parts/cylinder_head").json()
    assert part["hotspot"]["manual_page"] == 42
    assert any(spec["value"] == "63" and spec["verified"] for spec in part["specs"])
    health = client.get("/api/health")
    assert health.json()["name"] == "Telemetry and Interface Module (T.I.M.)"
