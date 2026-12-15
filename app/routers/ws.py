"""Garage WebSocket for live telemetry and voice state."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.services.garage_bus import bus

router = APIRouter()


async def _handle_ws_message(device_id: int, payload: dict) -> None:
    kind = payload.get("type")
    if kind == "ping":
        await bus.publish(device_id, {"type": "pong", "device_id": device_id})
    elif kind == "voice_state":
        state = payload.get("state", "idle")
        if state in {"idle", "listening", "transcribing", "thinking", "speaking"}:
            await bus.publish(device_id, {"type": "voice_state", "state": state, "device_id": device_id})


@router.websocket("/ws/garage/{device_id}")
async def ws_garage(websocket: WebSocket, device_id: int):
    await websocket.accept()
    slot = bus.register(device_id)

    async def pump() -> None:
        while True:
            message = await slot.queue.get()
            await websocket.send_json(message)

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            payload = await websocket.receive_json()
            if isinstance(payload, dict):
                await _handle_ws_message(device_id, payload)
    except WebSocketDisconnect:
        pass
    finally:
        pump_task.cancel()
        try:
            await pump_task
        except (asyncio.CancelledError, Exception):
            pass
        bus.unregister(device_id, slot)
