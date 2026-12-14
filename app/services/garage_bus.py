"""Telemetry and Interface Module (T.I.M.) — garage WebSocket bus."""

from __future__ import annotations

import asyncio
from collections import defaultdict


class Slot:
    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=200)


class GarageBus:
    def __init__(self) -> None:
        self.rooms: dict[int, set[Slot]] = defaultdict(set)

    def register(self, device_id: int) -> Slot:
        slot = Slot()
        self.rooms[int(device_id)].add(slot)
        return slot

    def unregister(self, device_id: int, slot: Slot) -> None:
        self.rooms[int(device_id)].discard(slot)

    async def publish(self, device_id: int, message: dict) -> None:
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
