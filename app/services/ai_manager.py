"""Telemetry and Interface Module (T.I.M.) — shop-floor prompt and local answers."""

from __future__ import annotations

from typing import AsyncIterator

from app.services import llm_client
from app.services.llm_client import complete

SHOP_FLOOR_PROMPT = """You are T.I.M., the Telemetry and Interface Module, a shop-floor copilot beside the machine.
Speak exact numbers, units, and the next physical step first.
No greetings, no disclaimers, no fluff.
If a figure is not in the verified specs or the live PIDs, say it is not verified.
"""


def ask(question: str, context: str, timeout: float | None = None, cancel=None) -> str | None:
    """One bounded question. `cancel` is a threading.Event the caller may set."""
    if cancel is not None and getattr(cancel, "is_set", lambda: False)():
        return None
    prompt = f"{SHOP_FLOOR_PROMPT}\nContext:\n{context}\n\nQuestion: {question}\nAnswer:"
    return complete(prompt, timeout=timeout, cancel=cancel)


def messages_for(question: str, context: str) -> list[dict]:
    return [
        {"role": "system", "content": SHOP_FLOOR_PROMPT},
        {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"},
    ]


async def stream_answer(
    question: str,
    context: str,
    tools: list[dict] | None = None,
    timeout: float | None = None,
) -> AsyncIterator[dict]:
    """Streams the shop-floor answer, chunk by chunk, from whichever studio answers."""
    async for chunk in llm_client.stream_chat(messages_for(question, context), tools=tools, timeout=timeout):
        yield chunk


def health(timeout: float = 0.5) -> dict:
    """Live endpoint health for the settings page."""
    rows = llm_client.probe_health(timeout=timeout)
    return {
        "endpoints": rows,
        "any_ok": any(row["ok"] for row in rows),
        "probed_at": llm_client.last_health().get("probed_at"),
    }
