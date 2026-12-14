"""Garage WebSocket broadcasts telemetry, auto-explode, and manual sync."""


def _device(client) -> int:
    response = client.post("/api/devices", json={"name": "Bus", "kind": "vehicle"})
    assert response.status_code == 200
    return response.json()["id"]


def _collect(socket, limit=12):
    messages = []
    for _ in range(limit):
        messages.append(socket.receive_json())
    return messages


def test_tick_dtc_and_scene_command(client):
    device_id = _device(client)
    with client.websocket_connect(f"/ws/garage/{device_id}") as socket:
        started = client.post(
            f"/api/devices/{device_id}/telemetry/start",
            json={"mode": "simulator", "scenario": "vacuum_leak_p0171"},
        )
        assert started.status_code == 200
        messages = _collect(socket)
    kinds = {message["type"] for message in messages}
    assert "telemetry_tick" in kinds
    assert "dtc_alert" in kinds
    assert "scene_command" in kinds
    scene = next(message for message in messages if message["type"] == "scene_command" and message.get("highlight"))
    assert scene["explode"] == 0.55
    meshes = {item["mesh"] for item in scene["highlight"]}
    assert "maf_sensor" in meshes
    assert any(item["color"] == "#e53935" for item in scene["highlight"])
    assert any(item["color"] == "#ffb300" for item in scene["highlight"])


def test_manual_sync_over_websocket(client):
    device_id = _device(client)
    with client.websocket_connect(f"/ws/garage/{device_id}") as socket:
        response = client.post(
            f"/api/devices/{device_id}/voice/command",
            json={"text": "open manual page 42"},
        )
        assert response.status_code == 200
        messages = _collect(socket, limit=3)
    manual = next(message for message in messages if message["type"] == "manual_sync")
    assert manual["page"] == 42
    assert manual["action"] == "open"
