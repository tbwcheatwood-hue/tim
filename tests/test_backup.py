"""One-button backup and restore of the local data folder."""

from __future__ import annotations

import io
import json
import zipfile

from app.config import settings
from app.services.extensions.obd import manager
from scripts.seed_demo import seed_demo


def test_backup_and_restore_roundtrip(client):
    info = seed_demo()
    device_id = info["device_id"]
    device = client.get(f"/api/devices/{device_id}").json()
    manual = device["manuals"][0]
    figure = client.post(
        f"/api/devices/{device_id}/figures",
        json={"manual_id": manual["id"], "title": "Cylinder head", "page_index": 41},
    ).json()
    client.post(
        f"/api/devices/{device_id}/telemetry/start",
        json={"mode": "simulator", "scenario": "vacuum_leak_p0171"},
    )
    snapshot = client.post(f"/api/devices/{device_id}/telemetry/snapshot").json()
    assert snapshot["source_mode"] == "simulator"

    backup = client.get("/api/backup")
    assert backup.status_code == 200
    assert backup.headers["content-type"] == "application/zip"
    assert "T.I.M.-backup-" in backup.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(backup.content)) as archive:
        names = archive.namelist()
        assert "tim-backup.json" in names
        assert "tim.db" in names
        assert any(name.startswith("uploads/") for name in names)
        manifest = json.loads(archive.read("tim-backup.json"))
        assert manifest["format"] == "tim-backup"
        assert manifest["counts"]["devices"] >= 1
        assert manifest["counts"]["figures"] == 1
        assert manifest["counts"]["specs"] >= 13
        assert manifest["counts"]["snapshots"] == 1

    # Change and add data after the backup.
    client.patch(f"/api/devices/{device_id}", json={"name": "Changed after backup"})
    client.delete(f"/api/figures/{figure['id']}")
    extra = client.post("/api/devices", json={"name": "Added after backup", "kind": "vehicle"}).json()
    assert client.get(f"/api/devices/{device_id}").json()["figures"] == []

    restored = client.post(
        "/api/backup/restore",
        files={"file": ("T.I.M.-backup.zip", backup.content, "application/zip")},
    )
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["ok"] is True
    assert body["counts"]["figures"] == 1
    assert body["counts"]["snapshots"] == 1

    after = client.get(f"/api/devices/{device_id}").json()
    assert after["device"]["name"] == "1998 Honda CR-V B20B"
    assert after["figures"][0]["title"] == "Cylinder head"
    assert any(spec["value"] == "63" and spec["verified"] for spec in after["specs"])
    page = client.get(f"/api/manuals/{manual['id']}/file")
    assert page.status_code == 200
    assert page.content.startswith(b"%PDF")
    snapshots = client.get(f"/api/devices/{device_id}/telemetry/snapshots").json()
    assert [row["id"] for row in snapshots] == [snapshot["snapshot_id"]]
    assert snapshots[0]["source_mode"] == "simulator"
    assert client.get(f"/api/devices/{extra['id']}").status_code == 404
    assert manager.get(device_id) is None


def test_restore_keeps_the_desktop_cache_and_log(client):
    client.post("/api/devices", json={"name": "Before", "kind": "vehicle"})
    backup = client.get("/api/backup").content
    data_dir = settings.data_dir
    (data_dir / "tim.log").write_text("log line\n", encoding="utf-8")
    cache = data_dir / "desktop-cache"
    cache.mkdir(exist_ok=True)
    (cache / "cache.bin").write_bytes(b"cache")
    client.post("/api/devices", json={"name": "After", "kind": "vehicle"})

    restored = client.post("/api/backup/restore", files={"file": ("backup.zip", backup, "application/zip")})
    assert restored.status_code == 200, restored.text
    assert (data_dir / "tim.log").read_text(encoding="utf-8") == "log line\n"
    assert (cache / "cache.bin").read_bytes() == b"cache"
    names = [device["name"] for device in client.get("/api/devices").json()]
    assert names == ["Before"]


def test_restore_rejects_files_that_are_not_tim_backups(client):
    device = client.post("/api/devices", json={"name": "Keep me", "kind": "vehicle"}).json()

    not_zip = client.post(
        "/api/backup/restore",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert not_zip.status_code == 400

    unsafe_buffer = io.BytesIO()
    with zipfile.ZipFile(unsafe_buffer, "w") as archive:
        archive.writestr("../escape.txt", "bad")
        archive.writestr("tim-backup.json", json.dumps({"format": "tim-backup", "format_version": 1}))
        archive.writestr("tim.db", b"not a database")
    unsafe = client.post(
        "/api/backup/restore",
        files={"file": ("bad.zip", unsafe_buffer.getvalue(), "application/zip")},
    )
    assert unsafe.status_code == 400
    assert not (settings.data_dir.parent / "escape.txt").exists()

    broken_buffer = io.BytesIO()
    with zipfile.ZipFile(broken_buffer, "w") as archive:
        archive.writestr("tim-backup.json", json.dumps({"format": "tim-backup", "format_version": 1}))
        archive.writestr("tim.db", b"not a database at all")
    broken = client.post(
        "/api/backup/restore",
        files={"file": ("broken.zip", broken_buffer.getvalue(), "application/zip")},
    )
    assert broken.status_code == 400

    newer_buffer = io.BytesIO()
    with zipfile.ZipFile(newer_buffer, "w") as archive:
        archive.writestr("tim-backup.json", json.dumps({"format": "tim-backup", "format_version": 99}))
        archive.writestr("tim.db", b"not a database at all")
    newer = client.post(
        "/api/backup/restore",
        files={"file": ("newer.zip", newer_buffer.getvalue(), "application/zip")},
    )
    assert newer.status_code == 400
    assert "newer" in newer.json()["detail"]

    assert client.get(f"/api/devices/{device['id']}").status_code == 200
    assert client.get("/api/devices").json()[0]["name"] == "Keep me"


def test_settings_page_shows_backup_buttons(client):
    page = client.get("/settings")
    assert page.status_code == 200
    assert 'id="backup-download"' in page.text
    assert 'id="restore-file"' in page.text
    assert 'href="/api/backup"' in page.text
