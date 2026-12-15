"""Typed garage events, rate limiting, and backpressure on slow subscribers."""

import asyncio

import pytest

from app.services.garage_bus import (
    AiDiagnosis,
    DtcAlert,
    GarageBus,
    TelemetryTick,
    event_to_message,
    parse_event,
)


def test_typed_events_serialize_to_messages():
    tick = TelemetryTick(
        device_id=7,
        session_id=2,
        pids={"rpm": 812.5},
        dtcs=["P0171"],
        source_mode="simulator",
    )
    message = event_to_message(tick)
    assert message["type"] == "telemetry_tick"
    assert message["device_id"] == 7
    assert message["pids"]["rpm"] == 812.5
    assert message["dtcs"] == ["P0171"]
    assert message["source_mode"] == "simulator"
    assert parse_event(message).type == "telemetry_tick"

    alert = DtcAlert(device_id=7, dtcs=["P0303"], pids={"rpm": 700.0})
    assert event_to_message(alert)["dtcs"] == ["P0303"]

    plain = {"type": "manual_sync", "device_id": 7, "action": "open", "page": 42, "manual": {"id": 1}}
    parsed = parse_event(plain)
    assert parsed.type == "manual_sync"
    assert parsed.page == 42
    # Extra keys from existing publishers survive the typed round trip.
    assert event_to_message(parsed)["manual"] == {"id": 1}

    unknown = parse_event({"type": "custom_thing", "device_id": 3, "x": 1})
    assert unknown.type == "custom_thing"

    with pytest.raises(TypeError):
        event_to_message("not an event")


def test_publish_accepts_models_and_dicts_and_keeps_order():
    async def scenario():
        bus = GarageBus(tick_hz=0, queue_size=10)
        slot = bus.register(5)
        await bus.publish(5, TelemetryTick(device_id=5, pids={"rpm": 900}))
        await bus.publish(5, {"type": "voice_state", "state": "thinking", "device_id": 5})
        await bus.publish(5, AiDiagnosis(device_id=5, diagnosis={"summary": "ok"}))

        first = await asyncio.wait_for(slot.queue.get(), timeout=0.5)
        second = await asyncio.wait_for(slot.queue.get(), timeout=0.5)
        third = await asyncio.wait_for(slot.queue.get(), timeout=0.5)
        assert first["type"] == "telemetry_tick"
        assert first["pids"]["rpm"] == 900
        assert second == {"type": "voice_state", "state": "thinking", "device_id": 5}
        assert third["type"] == "ai_diagnosis"
        assert third["diagnosis"]["summary"] == "ok"
        assert slot.queue.empty()

    asyncio.run(scenario())


def test_queue_get_waits_for_publish():
    async def scenario():
        bus = GarageBus(tick_hz=0)
        slot = bus.register(4)
        waiter = asyncio.create_task(slot.queue.get())
        await asyncio.sleep(0.01)
        assert not waiter.done()
        await bus.publish(4, {"type": "pong", "device_id": 4})
        item = await asyncio.wait_for(waiter, timeout=0.5)
        assert item["type"] == "pong"

    asyncio.run(scenario())


def test_tick_rate_limit_drops_excess_ticks():
    async def scenario():
        now = {"t": 100.0}
        bus = GarageBus(tick_hz=5, queue_size=10, clock=lambda: now["t"])
        slot = bus.register(1)
        for index in range(5):
            await bus.publish(1, TelemetryTick(device_id=1, pids={"rpm": 800 + index}))
        assert slot.queue.qsize() == 1
        assert bus.dropped_ticks == 4
        assert slot.queue.get_nowait()["pids"]["rpm"] == 800

        # Still inside the 0.2s window: dropped, nothing queued.
        await bus.publish(1, TelemetryTick(device_id=1, pids={"rpm": 900}))
        assert slot.queue.empty()

        now["t"] += 0.25
        await bus.publish(1, TelemetryTick(device_id=1, pids={"rpm": 910}))
        await bus.publish(1, TelemetryTick(device_id=1, pids={"rpm": 920}))
        assert slot.queue.qsize() == 1
        assert slot.queue.get_nowait()["pids"]["rpm"] == 910

        # Non-tick events are never rate limited.
        await bus.publish(1, {"type": "voice_state", "state": "idle", "device_id": 1})
        assert slot.queue.get_nowait()["type"] == "voice_state"

    asyncio.run(scenario())


def test_slow_subscriber_gets_latest_tick_and_keeps_non_ticks():
    async def scenario():
        bus = GarageBus(tick_hz=0, queue_size=3)
        slot = bus.register(2)
        await bus.publish(2, {"type": "dtc_alert", "device_id": 2, "dtcs": ["P0171"], "pids": {}})
        await bus.publish(2, TelemetryTick(device_id=2, pids={"rpm": 800}))
        await bus.publish(2, TelemetryTick(device_id=2, pids={"rpm": 850}))
        await bus.publish(2, TelemetryTick(device_id=2, pids={"rpm": 900}))
        await bus.publish(2, {"type": "voice_state", "state": "speaking", "device_id": 2})
        items = slot.queue.items()
        assert [item["type"] for item in items] == ["dtc_alert", "telemetry_tick", "voice_state"]
        tick = next(item for item in items if item["type"] == "telemetry_tick")
        assert tick["pids"]["rpm"] == 900
        assert slot.coalesced_ticks == 2
        assert slot.dropped_ticks == 0

        # A queue full of non-tick events keeps them; only a pending tick is dropped.
        crowded = GarageBus(tick_hz=0, queue_size=2)
        slow = crowded.register(3)
        for index in range(6):
            await crowded.publish(3, {"type": "voice_state", "state": f"s{index}", "device_id": 3})
        await crowded.publish(3, TelemetryTick(device_id=3, pids={"rpm": 700}))
        await crowded.publish(3, TelemetryTick(device_id=3, pids={"rpm": 750}))
        kinds = [item["type"] for item in slow.queue.items()]
        assert kinds.count("voice_state") == 6
        ticks = [item for item in slow.queue.items() if item["type"] == "telemetry_tick"]
        assert len(ticks) == 1
        assert ticks[0]["pids"]["rpm"] == 750

        # Unregister stops delivery to that subscriber.
        crowded.unregister(3, slow)
        before = slow.queue.qsize()
        await crowded.publish(3, {"type": "pong", "device_id": 3})
        assert slow.queue.qsize() == before

    asyncio.run(scenario())
