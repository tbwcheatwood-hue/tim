"""Telemetry and Interface Module (T.I.M.) — process-wide async loop handle."""

from __future__ import annotations

import asyncio
from typing import Any, Coroutine

_loop: asyncio.AbstractEventLoop | None = None


def set_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _loop
    _loop = loop


def schedule(coro: Coroutine[Any, Any, Any]) -> asyncio.Future | None:
    if _loop is None or not _loop.is_running():
        coro.close()
        return None
    return asyncio.run_coroutine_threadsafe(coro, _loop)
