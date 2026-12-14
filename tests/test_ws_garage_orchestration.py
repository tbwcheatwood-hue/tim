"""Garage WebSocket broadcasts telemetry, state snapshots, and tool commands."""

import asyncio

from app import db
from app.services import runtime
from app.services.garage_bus import bus
from app.services.orchestrator import run_tool


def _device(client) -> int:
    response = client.post("/api/devices", json={"name": "Bus", "kind": "vehicle"})
    assert response.status_code == 200
    return response.json()["id"]


def _collect_without_snapshot(socket, limit=12):
    """Reads up to ``limit`` messages, skipping the garage_state snapshot."""
    messages = []
    for _ in range(limit):
        message = socket.receive_json()
        if message.get("type") == "garage_state":
            continue
        messages.append(message)
    return messages


def test_tick_dtc_and_scene_command(client):
    device_id = _device(client)
    with client.websocket_connect(f"/ws/garage/{device_id}") as socket:
        snapshot = socket.receive_json()
        assert snapshot["type"] == "garage_state"
        assert snapshot["active_vehicle"]["id"] == device_id
        started = client.post(
            f"/api/devices/{device_id}/telemetry/start",
            json={"mode": "simulator", "scenario": "vacuum_leak_p0171"},
        )
        assert started.status_code == 200
        messages = _collect_without_snapshot(socket)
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
        messages = _collect_without_snapshot(socket, limit=4)
    manual = next(message for message in messages if message["type"] == "manual_sync")
    assert manual["page"] == 42
    assert manual["action"] == "open"


def test_socket_churn_leaves_no_rooms_behind(client):
    device_id = _device(client)
    for _ in range(5):
        with client.websocket_connect(f"/ws/garage/{device_id}") as socket:
            assert socket.receive_json()["type"] == "garage_state"
            assert bus.client_count(device_id) == 1
        assert bus.client_count(device_id) == 0
        assert device_id not in bus.rooms


def test_broadcast_survives_full_queues_and_listener_churn():
    db.reset_db()

    async def scenario():
        bus.rooms.clear()
        device_id = 77
        slot = bus.register(device_id)
        # More messages than the queue holds: the oldest are dropped, never raised.
        for index in range(260):
            await bus.publish(
                device_id, {"type": "telemetry_tick", "pids": {"rpm": float(index)}, "dtcs": []}
            )
        assert slot.queue.qsize() <= 200

        # A listener that unregisters mid-broadcast must not break the publish.
        def listener(target_id, _message):
            for live in list(bus.rooms.get(device_id, ())):
                bus.unregister(target_id, live)

        bus.add_listener(listener)
        try:
            await bus.publish(device_id, {"type": "voice_state", "state": "listening"})
            await bus.publish_state(device_id)
        finally:
            bus.remove_listener(listener)
        assert bus.client_count(device_id) == 0
        assert device_id not in bus.rooms

    asyncio.run(scenario())


def test_two_clients_share_the_same_stream_and_late_joiners_get_a_snapshot(client):
    device_id = _device(client)
    with client.websocket_connect(f"/ws/garage/{device_id}") as first:
        with client.websocket_connect(f"/ws/garage/{device_id}") as second:
            assert first.receive_json()["type"] == "garage_state"
            assert second.receive_json()["type"] == "garage_state"
            started = client.post(
                f"/api/devices/{device_id}/telemetry/start",
                json={"mode": "simulator", "scenario": "vacuum_leak"},
            )
            assert started.status_code == 200
            first_kinds = {message["type"] for message in _collect_without_snapshot(first, limit=8)}
            second_kinds = {message["type"] for message in _collect_without_snapshot(second, limit=8)}
        assert "telemetry_tick" in first_kinds
        assert "telemetry_tick" in second_kinds

        # A phone that joins mid-session is mirrored immediately.
        with client.websocket_connect(f"/ws/garage/{device_id}") as late:
            snapshot = late.receive_json()
    assert snapshot["type"] == "garage_state"
    assert snapshot["live_pids"], snapshot
    assert "P0171" in snapshot["active_dtcs"]
    assert snapshot["source_mode"] == "simulator"
    assert bus.state(device_id)["active_vehicle"]["id"] == device_id


def test_tool_calls_publish_lab_and_manual_commands():
    db.reset_db()

    async def scenario():
        runtime.set_loop(asyncio.get_running_loop())
        device_id = db.create_device("Tools", "vehicle")["id"]
        seen: list = []

        def listen(_device_id, message):
            seen.append(message)

        bus.add_listener(listen)
        try:
            focus = await run_tool(
                device_id,
                "focus_3d_part",
                {"part_id": "maf_sensor", "explode": True, "fault_level": "critical"},
            )
            manual = await run_tool(
                device_id,
                "open_manual_page",
                {"manual_id": "1", "page_num": 42, "highlight_term": "torque"},
            )
            dtcs = await run_tool(device_id, "get_active_dtcs", {})
            pids = await run_tool(device_id, "get_live_pids", {"pids": ["rpm"]})
        finally:
            bus.remove_listener(listen)

        assert focus["ok"] is True
        assert manual["ok"] is True
        assert dtcs["ok"] is True
        assert pids["ok"] is True
        lab = next(message for message in seen if message["type"] == "lab3d.command")
        assert lab["part_id"] == "maf_sensor"
        assert lab["explode"] is True
        assert lab["fault_level"] == "critical"
        opened = next(message for message in seen if message["type"] == "manual_sync")
        assert opened["page"] == 42
        assert opened["highlight"] == "torque"
        unknown = await run_tool(device_id, "no_such_tool", {})
        assert unknown["ok"] is False

        # Malformed model arguments are answered, not raised.
        for name, arguments in (
            ("lookup_spec", {"vehicle_id": "not-a-number", "query": "torque"}),
            ("lookup_spec", {}),
            ("get_live_pids", {"pids": [None, 7, "rpm"]}),
            ("open_manual_page", {"manual_id": None, "page_num": "abc"}),
            ("focus_3d_part", {}),
        ):
            result = await run_tool(device_id, name, arguments)
            assert isinstance(result, dict)
            assert "ok" in result

    asyncio.run(scenario())
