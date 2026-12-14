"""Telemetry and Interface Module (T.I.M.) — garage WebSocket bus and shared state.

Every connected client joins one per-device room. Besides fanning out live
messages, the bus keeps a small state snapshot (vehicle, active codes, current
diagnostic step, latest PIDs, voice state, recording state) so a phone or tablet
that connects mid-session is mirrored immediately instead of waiting for the
next tick.
"""

from __future__ import annotations

import asyncio
import copy
from collections import defaultdict

STATE_DEFAULTS: dict = {
    "active_vehicle": None,
    "active_dtcs": [],
    "diagnostic_step": None,
    "live_pids": {},
    "voice_state": "idle",
    "recording": None,
    "source_mode": None,
}


class Slot:
    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=200)


class GarageBus:
    def __init__(self) -> None:
        self.rooms: dict[int, set[Slot]] = defaultdict(set)
        self._state: dict[int, dict] = {}
        self.listeners: list = []

    def add_listener(self, callback) -> None:
        """Registers a sync observer, e.g. the TTS barge-in watch."""
        if callback not in self.listeners:
            self.listeners.append(callback)

    def remove_listener(self, callback) -> None:
        if callback in self.listeners:
            self.listeners.remove(callback)

    def _notify(self, device_id: int, message: dict) -> None:
        for listener in list(self.listeners):
            try:
                listener(int(device_id), message)
            except Exception:  # noqa: BLE001 -- a listener must never break the bus
                continue

    # ---------------------------------------------------------- rooms ----

    def register(self, device_id: int) -> Slot:
        slot = Slot()
        self.rooms[int(device_id)].add(slot)
        return slot

    def unregister(self, device_id: int, slot: Slot) -> None:
        room = self.rooms.get(int(device_id))
        if room is None:
            return
        room.discard(slot)
        if not room:
            # defaultdict would otherwise keep one empty set per device forever.
            self.rooms.pop(int(device_id), None)

    def client_count(self, device_id: int) -> int:
        return len(self.rooms.get(int(device_id), ()))

    # ---------------------------------------------------------- state ----

    def state(self, device_id: int) -> dict:
        stored = self._state.get(int(device_id)) or {}
        snapshot = copy.deepcopy(STATE_DEFAULTS)
        snapshot.update(copy.deepcopy(stored))
        snapshot["device_id"] = int(device_id)
        return snapshot

    def set_state(self, device_id: int, key: str, value) -> None:
        if key not in STATE_DEFAULTS:
            return
        room = self._state.setdefault(int(device_id), {})
        room[key] = copy.deepcopy(value)

    def update_state(self, device_id: int, values: dict) -> None:
        for key, value in (values or {}).items():
            self.set_state(device_id, key, value)

    def snapshot_message(self, device_id: int) -> dict:
        payload = self.state(device_id)
        payload["type"] = "garage_state"
        return payload

    # ------------------------------------------------------- messages ----

    def _absorb(self, device_id: int, message: dict) -> None:
        """Folds an outgoing message into the snapshot other clients inherit."""
        kind = message.get("type")
        if kind == "telemetry_tick":
            self.update_state(device_id, {
                "live_pids": message.get("pids") or {},
                "active_dtcs": message.get("dtcs") or [],
                "source_mode": message.get("source_mode"),
            })
        elif kind == "dtc_alert":
            self.update_state(device_id, {
                "active_dtcs": message.get("dtcs") or [],
                "live_pids": message.get("pids") or {},
            })
        elif kind == "voice_state":
            self.set_state(device_id, "voice_state", message.get("state") or "idle")
        elif kind == "diagnostic_step":
            self.set_state(device_id, "diagnostic_step", {
                "code": message.get("code"),
                "step": message.get("step"),
            })
        elif kind == "diagnostic_tree_end":
            self.set_state(device_id, "diagnostic_step", None)
        elif kind == "recording_state":
            self.set_state(device_id, "recording", {
                "session_id": message.get("session_id"),
                "recording": bool(message.get("recording")),
                "samples": message.get("samples", 0),
            })
        elif kind in {"device_state", "garage_state"}:
            self.set_state(device_id, "active_vehicle", message.get("vehicle") or message.get("active_vehicle"))
            if message.get("active_dtcs") is not None:
                self.set_state(device_id, "active_dtcs", message.get("active_dtcs"))

    async def publish(self, device_id: int, message: dict) -> None:
        self._absorb(device_id, message)
        self._notify(device_id, message)
        for slot in list(self.rooms.get(int(device_id), ())):
            if slot.queue.full():
                try:
                    slot.queue.get_nowait()
                except asyncio.QueueEmpty:
                    continue
            try:
                slot.queue.put_nowait(message)
            except asyncio.QueueFull:
                continue

    async def publish_state(self, device_id: int) -> None:
        """Sends the whole snapshot to every client in the room."""
        message = self.snapshot_message(device_id)
        for slot in list(self.rooms.get(int(device_id), ())):
            if slot.queue.full():
                try:
                    slot.queue.get_nowait()
                except asyncio.QueueEmpty:
                    continue
            try:
                slot.queue.put_nowait(message)
            except asyncio.QueueFull:
                continue


bus = GarageBus()
