"""Telemetry and Interface Module (T.I.M.) — hybrid manual search and streaming copilot endpoints."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app import db
from app.routers.common import _device_or_404
from app.services import orchestrator
from app.services.extensions.tts import speak_stream
from app.services.query_service import search

router = APIRouter(tags=["copilot"])


class CopilotQuestion(BaseModel):
    question: str = Field(min_length=1)
    speak: bool = False


def _sse(payload: dict) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


@router.get("/api/devices/{device_id}/search")
def api_hybrid_search(device_id: int, q: str = "", limit: int = 5):
    """Hybrid FTS + vector search over indexed manuals with page, section, and snippet."""
    _device_or_404(device_id)
    try:
        count = max(1, min(int(limit or 5), 20))
    except (TypeError, ValueError):
        count = 5
    query = (q or "").strip()
    if not query:
        return {"query": q, "results": []}
    return {"query": q, "results": search(device_id, query, limit=count)}


@router.post("/api/devices/{device_id}/copilot/stream")
async def api_copilot_stream(device_id: int, body: CopilotQuestion):
    """Server-sent events: token events as the answer streams, then one done event with sources."""
    _device_or_404(device_id)
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="A question is required")

    async def events():
        queue: asyncio.Queue[str | None] | None = None
        speaker: asyncio.Task | None = None
        if body.speak:
            queue = asyncio.Queue()

            async def token_source():
                while True:
                    item = await queue.get()
                    if item is None:
                        return
                    yield item

            engine = db.all_settings().get("tts_engine") or "auto"
            speaker = asyncio.create_task(speak_stream(token_source(), engine=engine))
        try:
            async for event in orchestrator.stream_copilot(device_id, question):
                if event.get("type") == "token":
                    if queue is not None:
                        await queue.put(event["text"])
                    yield _sse({"type": "token", "text": event["text"]})
                elif event.get("type") == "done":
                    if queue is not None:
                        await queue.put(None)
                    if speaker is not None:
                        try:
                            await speaker
                        except Exception:
                            pass
                        speaker = None
                    yield _sse(
                        {
                            "type": "done",
                            "answer": event["answer"],
                            "sources": event["sources"],
                            "used_llm": bool(event.get("used_llm")),
                        }
                    )
        finally:
            # The client can close the stream before the done event.
            if speaker is not None:
                speaker.cancel()
                try:
                    await speaker
                except (asyncio.CancelledError, Exception):
                    pass

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
