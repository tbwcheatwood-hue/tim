"""Telemetry and Interface Module (T.I.M.) — shop-floor prompt and local answers."""

from __future__ import annotations

from app.services.llm_client import complete

SHOP_FLOOR_PROMPT = """You are T.I.M., the Telemetry and Interface Module, a shop-floor copilot beside the machine.
Speak exact numbers, units, and the next physical step first.
No greetings, no disclaimers, no fluff.
If a figure is not in the verified specs or the live PIDs, say it is not verified.
"""


def ask(question: str, context: str) -> str | None:
    prompt = f"{SHOP_FLOOR_PROMPT}\nContext:\n{context}\n\nQuestion: {question}\nAnswer:"
    return complete(prompt)
