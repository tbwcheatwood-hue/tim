"""Telemetry and Interface Module (T.I.M.) — garage WebSocket bus.

Typed events, per-device telemetry rate limiting, and bounded per-subscriber
queues that coalesce pending telemetry ticks. A slow WebSocket client gets the
newest reading instead of a backlog, and non-tick events are never dropped in
favour of a tick.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import defaultdict, deque
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field


class Event(BaseModel):
    """Base event. Extra keys are kept so existing publishers need no change."""

    model_config = ConfigDict(extra="allow")
    type: str
    device_id: int | None = None


class TelemetryTick(Event):
    type: Literal["telemetry_tick"] = "telemetry_tick"
    session_id: int | None = None
    captured_at: str | None = None
    pids: dict[str, Any] = Field(default_factory=dict)
    dtcs: list[str] = Field(default_factory=list)
    pending_dtcs: list[str] = Field(default_factory=list)
    scenario: str | None = None
    source_mode: str | None = None
    connected: bool | None = None
    error: str | None = None
    freeze_frames: dict[str, Any] = Field(default_factory=dict)


class DtcAlert(Event):
    type: Literal["dtc_alert"] = "dtc_alert"
    dtcs: list[str] = Field(default_factory=list)
    pids: dict[str, Any] = Field(default_factory=dict)


class AiDiagnosis(Event):
    type: Literal["ai_diagnosis"] = "ai_diagnosis"
    diagnosis: dict[str, Any] = Field(default_factory=dict)


class VoiceState(Event):
    type: Literal["voice_state"] = "voice_state"
    state: str = "idle"


class ManualSync(Event):
    type: Literal["manual_sync"] = "manual_sync"
    action: str | None = None
    page: int | None = None
    manual_id: int | None = None


class Pong(Event):
    type: Literal["pong"] = "pong"


EVENT_TYPES: dict[str, type[Event]] = {
    "telemetry_tick": TelemetryTick,
    "dtc_alert": DtcAlert,
    "ai_diagnosis": AiDiagnosis,
    "voice_state": VoiceState,
    "manual_sync": ManualSync,
    "pong": Pong,
}

TICK_EVENT = "telemetry_tick"
DEFAULT_TICK_HZ = 10.0


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def event_to_message(payload: Event | dict) -> dict:
    """Turn a typed event or plain dict into the JSON-ready message for clients."""
    if isinstance(payload, BaseModel):
        return payload.model_dump()
    if isinstance(payload, dict):
        return dict(payload)
    raise TypeError("Garage bus messages must be a dict or an Event model")


def parse_event(payload: Event | dict) -> Event:
    """Best-effort typed view of a message. Unknown types stay a plain Event."""
    if isinstance(payload, Event):
        return payload
    message = event_to_message(payload)
    model = EVENT_TYPES.get(str(message.get("type") or ""))
    if model is None:
        return Event(**message)
    return model(**message)


class SlotQueue:
    """Small asyncio-queue-compatible buffer for one WebSocket subscriber."""

    def __init__(self, maxsize: int = 200) -> None:
        self.maxsize = max(1, int(maxsize))
        self._items: deque[dict] = deque()
        self._waiters: list[asyncio.Future] = []

    def qsize(self) -> int:
        return len(self._items)

    def empty(self) -> bool:
        return not self._items

    def full(self) -> bool:
        return len(self._items) >= self.maxsize

    def items(self) -> list[dict]:
        return list(self._items)

    def _wake(self) -> None:
        for waiter in list(self._waiters):
            if not waiter.done():
                waiter.set_result(None)
        self._waiters.clear()

    def put_nowait(self, item: dict) -> None:
        if len(self._items) >= self.maxsize:
            raise asyncio.QueueFull
        self._items.append(item)
        self._wake()

    async def put(self, item: dict) -> None:
        self.put_nowait(item)

    def get_nowait(self) -> dict:
        if not self._items:
            raise asyncio.QueueEmpty
        return self._items.popleft()

    async def get(self) -> dict:
        while not self._items:
            waiter: asyncio.Future = asyncio.get_running_loop().create_future()
            self._waiters.append(waiter)
            try:
                await waiter
            finally:
                try:
                    self._waiters.remove(waiter)
                except ValueError:
                    pass
        return self._items.popleft()


class Slot:
    """One subscriber of a device room."""

    def __init__(self, queue_size: int = 200) -> None:
        self.queue = SlotQueue(maxsize=queue_size)
        self.device_id: int | None = None
        self.coalesced_ticks = 0
        self.dropped_ticks = 0
        self.dropped_events = 0


class GarageBus:
    """Publish/subscribe fan-out with rate limiting and tick coalescing.

    ``tick_hz`` caps telemetry_tick messages per device across all subscribers.
    Non-tick events pass through in order. Each subscriber keeps at most one
    pending tick; a new tick replaces the old one until the subscriber reads it.
    """

    def __init__(
        self,
        tick_hz: float | None = None,
        queue_size: int = 200,
        clock: Callable[[], float] | None = None,
    ) -> None:
        hz = _env_float("TIM_WS_TICK_HZ", DEFAULT_TICK_HZ) if tick_hz is None else float(tick_hz)
        self.tick_hz = hz
        self.tick_interval = (1.0 / hz) if hz and hz > 0 else 0.0
        self.queue_size = max(1, int(queue_size))
        self.rooms: dict[int, set[Slot]] = defaultdict(set)
        self._clock = clock or time.monotonic
        self._last_tick: dict[int, float] = {}
        self.dropped_ticks = 0

    def register(self, device_id: int) -> Slot:
        slot = Slot(self.queue_size)
        slot.device_id = int(device_id)
        self.rooms[int(device_id)].add(slot)
        return slot

    def unregister(self, device_id: int, slot: Slot) -> None:
        self.rooms[int(device_id)].discard(slot)

    def _tick_allowed(self, device_id: int) -> bool:
        if self.tick_interval <= 0:
            return True
        now = self._clock()
        last = self._last_tick.get(device_id)
        if last is not None and (now - last) < self.tick_interval:
            return False
        self._last_tick[device_id] = now
        return True

    def _enqueue(self, slot: Slot, payload: dict, kind: str) -> None:
        queue = slot.queue
        items = queue._items
        if kind == TICK_EVENT:
            # Replace a pending older tick instead of queuing a backlog.
            for index in range(len(items) - 1, -1, -1):
                if str(items[index].get("type") or "") == TICK_EVENT:
                    items[index] = payload
                    slot.coalesced_ticks += 1
                    return
            items.append(payload)
            queue._wake()
            # Hard safety cap: never let a slow reader grow without bound.
            while len(items) > queue.maxsize * 4:
                for index, item in enumerate(items):
                    if str(item.get("type") or "") == TICK_EVENT:
                        del items[index]
                        slot.dropped_ticks += 1
                        break
                else:
                    break
            return
        items.append(payload)
        queue._wake()
        if len(items) > queue.maxsize:
            # Make room by dropping a pending tick first, never a non-tick event.
            for index, item in enumerate(items):
                if str(item.get("type") or "") == TICK_EVENT:
                    del items[index]
                    slot.dropped_ticks += 1
                    break

    async def publish(self, device_id: int, message: Event | dict) -> None:
        payload = event_to_message(message)
        key = int(device_id)
        kind = str(payload.get("type") or "")
        if kind == TICK_EVENT and not self._tick_allowed(key):
            self.dropped_ticks += 1
            return
        for slot in list(self.rooms.get(key, ())):
            self._enqueue(slot, payload, kind)


bus = GarageBus()
