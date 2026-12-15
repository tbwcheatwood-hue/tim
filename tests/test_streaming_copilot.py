"""Streaming diagnostic copilot, live context injection, SSE endpoint, and sentence-level TTS."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fpdf import FPDF

from app import db
from app.routers.copilot import router
from app.services import llm_client, orchestrator
from app.services.extensions import tts
from app.services.extensions.obd import manager


def _pdf(pages: list[str]) -> bytes:
    pdf = FPDF()
    for text in pages:
        pdf.add_page()
        pdf.set_font("Helvetica", size=11)
        pdf.multi_cell(0, 6, text)
    return bytes(pdf.output())


def _device(client, name: str = "Copilot CR-V") -> int:
    response = client.post(
        "/api/devices",
        json={"name": name, "kind": "vehicle", "year": 1998, "make": "Honda", "model": "CR-V", "engine_code": "B20B"},
    )
    assert response.status_code == 200
    return response.json()["id"]


def _upload(client, device_id: int, data: bytes, name: str = "crv.pdf") -> dict:
    response = client.post(
        f"/api/devices/{device_id}/manuals",
        files={"file": (name, data, "application/pdf")},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture()
def api(client):
    """A small app that mounts only the copilot router, on the test database."""
    mini = FastAPI()
    mini.include_router(router)
    with TestClient(mini) as mini_client:
        yield mini_client


def _read_sse(text: str) -> list[dict]:
    events: list[dict] = []
    for block in text.split("\n\n"):
        block = block.strip()
        if block.startswith("data: "):
            events.append(json.loads(block[6:]))
    return events


class _FakeSession:
    mode = "simulator"
    connected = True
    latest = {
        "dtcs": ["P0171"],
        "pending_dtcs": ["P0303"],
        "pids": {"rpm": 880, "stft_b1": 21.3, "coolant_temp_c": 88},
        "freeze_frames": {"P0171": {"pids": {"rpm": 910, "stft_b1": 21.3}}},
    }


def test_copilot_search_endpoint_shape_and_errors(client, api):
    device_id = _device(client)
    _upload(client, device_id, _pdf(CRV_PAGE))
    found = api.get(f"/api/devices/{device_id}/search", params={"q": "36531-P2A-A01", "limit": 3})
    assert found.status_code == 200
    body = found.json()
    assert body["query"] == "36531-P2A-A01"
    first = body["results"][0]
    assert first["page_index"] == 0
    assert first["page_num"] == 1
    assert "CYLINDER HEAD" in (first["section"] or "").upper()
    assert "snippet" in first and "highlight" in first
    empty = api.get(f"/api/devices/{device_id}/search", params={"q": "   "})
    assert empty.json()["results"] == []
    missing = api.get("/api/devices/999999/search", params={"q": "torque"})
    assert missing.status_code == 404


CRV_PAGE = ["SECTION 6 CYLINDER HEAD\nCylinder head bolt torque: 63 Nm in two steps. Part number 36531-P2A-A01."]


def test_copilot_stream_falls_back_without_llm(client, api):
    device_id = _device(client)
    manual = _upload(client, device_id, _pdf(CRV_PAGE))
    db.upsert_spec(device_id, "Cylinder head bolt torque", "63", "Nm", 1, manual["id"], None, 1, "cylinder_head")

    started = time.perf_counter()
    response = api.post(
        f"/api/devices/{device_id}/copilot/stream",
        json={"question": "What is the cylinder head bolt torque?"},
    )
    elapsed = time.perf_counter() - started
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _read_sse(response.text)
    tokens = [event for event in events if event["type"] == "token"]
    assert tokens, "fallback answer must stream as token events"
    done = events[-1]
    assert done["type"] == "done"
    assert done["used_llm"] is False
    assert "63" in done["answer"] and "Nm" in done["answer"]
    assert "Cylinder head bolt torque" in done["answer"]
    assert done["sources"]
    assert done["sources"][0]["page_index"] == 0
    assert elapsed < 10

    missing = api.post("/api/devices/999999/copilot/stream", json={"question": "anything"})
    assert missing.status_code == 404
    blank = api.post(f"/api/devices/{device_id}/copilot/stream", json={"question": "   "})
    assert blank.status_code == 400


def test_collect_live_context_injects_dtcs_freeze_frame_specs_and_excerpts(client, monkeypatch):
    device_id = _device(client)
    manual = _upload(
        client,
        device_id,
        _pdf(["Intake manifold nut torque: 22 Nm. A split intake boot sets P0171 on this engine."]),
    )
    db.upsert_spec(device_id, "Intake manifold nut torque", "22", "Nm", 1, manual["id"], "17111-P3Y-000", 1, "intake_manifold")
    snapshot = client.post(f"/api/devices/{device_id}/telemetry/snapshot")
    assert snapshot.status_code == 200
    assert "freeze_frames" in snapshot.json()
    snapshot_id = snapshot.json()["snapshot_id"]

    monkeypatch.setattr(manager, "get", lambda _device_id: _FakeSession())

    context = orchestrator.collect_live_context(device_id)
    assert "P0171" in context["dtcs"]
    assert context["pending_dtcs"] == ["P0303"]
    assert context["freeze_frames"]["P0171"]["pids"]["stft_b1"] == 21.3
    assert any(spec["name"] == "Intake manifold nut torque" and spec["verified"] for spec in context["specs"])
    assert context["latest_snapshot"]["id"] == snapshot_id

    excerpts = orchestrator.collect_excerpts(device_id, "P0171 intake manifold leak")
    assert excerpts and excerpts[0]["manual_id"] == manual["id"]
    prompt = orchestrator.build_context_prompt(device_id, "What causes P0171?", context, excerpts)
    assert "P0171" in prompt
    assert "Pending DTCs: P0303" in prompt
    assert "Freeze frames:" in prompt and "stft_b1=21.3" in prompt
    assert "Intake manifold nut torque" in prompt
    assert "page 1" in prompt
    assert "Last saved snapshot" in prompt

    messages = orchestrator.build_messages(device_id, "What causes P0171?", context, excerpts)
    assert messages[0]["role"] == "system"
    assert "What causes P0171?" in messages[1]["content"]
    assert "stft_b1=21.3" in messages[1]["content"]
    assert "Intake manifold nut torque" in messages[1]["content"]

    result = asyncio.run(orchestrator.answer_copilot(device_id, "What is the intake manifold nut torque?"))
    assert result["used_llm"] is False
    assert "22" in result["answer"] and "Nm" in result["answer"]
    assert result["sources"][0]["manual_id"] == manual["id"]


def test_build_local_answer_covers_codes_and_empty_context():
    empty = {"dtcs": [], "pending_dtcs": [], "pids": {}, "freeze_frames": {}, "specs": [], "latest_snapshot": None}
    assert "No verified spec" in orchestrator.build_local_answer(1, "anything", empty, [])
    context = {
        "dtcs": ["P0171"],
        "specs": [{"name": "Intake manifold nut torque", "value": "22", "unit": "Nm", "verified": True, "source_page": 18, "part_number": "17111-P3Y-000"}],
    }
    answer = orchestrator.build_local_answer(1, "What are the intake manifold nuts torque?", context, [])
    assert "P0171" in answer
    assert "Intake manifold nut torque is 22 Nm (verified)" in answer
    assert "page 18" in answer and "17111-P3Y-000" in answer


def test_openai_stream_parser_emits_tokens_and_tool_calls():
    lines = [
        'data: {"choices":[{"delta":{"content":"Torque is "}}]}',
        'data: {"choices":[{"delta":{"content":"63 Nm."}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","function":{"name":"open_spec","arguments":"{\\"spec\\": "}}]}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"cylinder_head\\"}"}}]}}]}',
        "data: [DONE]",
        "not a data line",
        "data: {broken json",
    ]
    events = llm_client.parse_openai_stream(lines)
    tokens = [event["text"] for event in events if event["type"] == "token"]
    assert tokens == ["Torque is ", "63 Nm."]
    calls = [event for event in events if event["type"] == "tool_call"]
    assert len(calls) == 1
    assert calls[0]["id"] == "call_1"
    assert calls[0]["name"] == "open_spec"
    assert json.loads(calls[0]["arguments"]) == {"spec": "cylinder_head"}

    ollama_events = llm_client.parse_ollama_stream(
        [
            '{"message":{"content":"Hello "},"done":false}',
            '{"message":{"content":"there."},"done":false}',
            '{"message":{"content":""},"done":true}',
        ]
    )
    assert [event["text"] for event in ollama_events if event["type"] == "token"] == ["Hello ", "there."]


def test_stream_chat_sends_tools_and_streams_tokens(monkeypatch):
    captured: list[tuple[str, dict]] = []

    class FakeResponse:
        status_code = 200
        headers = {"content-type": "text/event-stream"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"Torque "}}]}'
            yield 'data: {"choices":[{"delta":{"content":"is 63 Nm."}}]}'
            yield 'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_9","function":{"name":"lookup_spec","arguments":"{}"}}]}}]}'
            yield "data: [DONE]"

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, json=None):
            captured.append((url, json or {}))
            return FakeResponse()

    monkeypatch.setattr(llm_client.httpx, "AsyncClient", FakeClient)
    tools = [{"type": "function", "function": {"name": "lookup_spec", "parameters": {"type": "object"}}}]

    async def collect():
        return [event async for event in llm_client.stream_chat([{"role": "user", "content": "torque?"}], tools=tools, timeout=1.0)]

    events = asyncio.run(collect())
    assert [event["text"] for event in events if event["type"] == "token"] == ["Torque ", "is 63 Nm."]
    tool_calls = [event for event in events if event["type"] == "tool_call"]
    assert tool_calls and tool_calls[0]["name"] == "lookup_spec"
    assert events[-1] == {"type": "done", "text": "Torque is 63 Nm.", "ok": True}
    assert captured
    assert captured[0][1]["stream"] is True
    assert captured[0][1]["tools"][0]["function"]["name"] == "lookup_spec"


def test_chat_with_tools_collects_content_and_calls(monkeypatch):
    async def fake_stream(messages, **kwargs):
        yield {"type": "token", "text": "Checking. "}
        yield {"type": "tool_call", "index": 0, "id": "c1", "name": "lookup_spec", "arguments": "{}"}
        yield {"type": "done", "text": "Checking. ", "ok": True}

    monkeypatch.setattr(llm_client, "stream_chat", fake_stream)
    result = asyncio.run(
        llm_client.chat_with_tools(
            [{"role": "user", "content": "x"}],
            [{"type": "function", "function": {"name": "lookup_spec"}}],
        )
    )
    assert result["ok"] is True
    assert result["content"] == "Checking. "
    assert result["tool_calls"][0]["name"] == "lookup_spec"


def test_stream_chat_reports_failure_when_no_llm_answers():
    async def collect():
        return [event async for event in llm_client.stream_chat([{"role": "user", "content": "hi"}], timeout=0.2)]

    events = asyncio.run(collect())
    assert events[-1]["type"] == "done"
    assert events[-1]["ok"] is False
    assert events[-1]["text"] == ""


def test_sentence_streamer_releases_sentences_as_tokens_arrive():
    streamer = tts.SentenceStreamer()
    assert streamer.feed("Cylinder head bolt ") == []
    assert streamer.feed("torque is 63 Nm. Next ") == ["Cylinder head bolt torque is 63 Nm."]
    assert streamer.feed("step: 29 Nm. Oil is 4.0 L.") == ["Next step: 29 Nm.", "Oil is 4.0 L."]
    assert streamer.feed(" More") == []
    assert streamer.flush() == ["More"]
    assert streamer.flush() == []
    assert tts.split_sentences("First. Second! Third?") == ["First.", "Second!", "Third?"]


def test_speak_stream_plays_each_sentence_as_it_completes(monkeypatch):
    rendered: list[str] = []
    played: list[bytes] = []

    def fake_render(text, engine="auto"):
        rendered.append(text)
        return b"RIFF" + text.encode("utf-8")

    def fake_play(wav):
        played.append(wav)
        return "fake"

    monkeypatch.setattr(tts, "render_speech", fake_render)

    async def tokens():
        for piece in ["Torque is ", "63 Nm. Next ", "step: ", "29 Nm. Done."]:
            yield piece

    spoken = asyncio.run(tts.speak_stream(tokens(), play=fake_play))
    assert rendered == ["Torque is 63 Nm.", "Next step: 29 Nm.", "Done."]
    assert spoken == rendered
    assert len(played) == 3
    assert played[0].startswith(b"RIFF")

    # Sync token iterables work too, and a broken TTS engine degrades quietly.
    def boom(*args, **kwargs):
        raise RuntimeError("no tts engine")

    monkeypatch.setattr(tts, "render_speech", boom)
    quiet = asyncio.run(tts.speak_stream(["Hello there."], play=fake_play))
    assert quiet == []
