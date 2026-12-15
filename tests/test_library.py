"""Device library, branding, and the seeded sample vehicle."""

from scripts.seed_demo import DEMO_NAME, seed_demo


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


def test_seed_demo_keeps_a_user_device_with_the_same_name(client):
    user = client.post(
        "/api/devices",
        json={
            "name": DEMO_NAME,
            "kind": "vehicle",
            "year": 1999,
            "make": "Honda",
            "model": "CR-V",
            "engine_code": "B20B",
            "notes": "My own car",
        },
    ).json()

    info = seed_demo()
    assert info["device_id"] != user["id"]
    assert info["name"] != DEMO_NAME
    mine = client.get(f"/api/devices/{user['id']}").json()
    assert mine["device"]["year"] == 1999
    assert mine["device"]["notes"] == "My own car"
    assert mine["specs"] == []
    assert mine["manuals"] == []

    again = seed_demo()
    assert again["device_id"] == info["device_id"]
    names = [device["name"] for device in client.get("/api/devices").json()]
    assert names.count(info["name"]) == 1
    assert names.count(DEMO_NAME) == 1


def test_old_device_table_gains_seed_tag(client):
    from app import db

    client.post("/api/devices", json={"name": "Old device", "kind": "vehicle"})
    db._run("ALTER TABLE devices DROP COLUMN seed_tag")
    before = {row["name"] for row in db._rows("PRAGMA table_info(devices)")}
    assert "seed_tag" not in before
    db.init_db()
    after = {row["name"] for row in db._rows("PRAGMA table_info(devices)")}
    assert "seed_tag" in after
    assert any(device["name"] == "Old device" for device in db.list_devices())
