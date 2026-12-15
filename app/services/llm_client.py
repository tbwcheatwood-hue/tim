"""Telemetry and Interface Module (T.I.M.) — local LLM client.

Supports OpenAI-compatible local servers (LM Studio, llama.cpp, vLLM, Ollama's
OpenAI endpoint) and native Ollama, for both one-shot completions and async
token streaming with structured tool-calling events.
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator

import httpx

from app.config import settings


def _settings_urls() -> tuple[str, str]:
    try:
        from app import db

        stored = db.all_settings()
    except Exception:
        stored = {}
    base = (stored.get("llm_base_url") or "").strip() or settings.llm_base_url
    ollama = (stored.get("ollama_url") or "").strip() or settings.ollama_url
    return base.rstrip("/"), ollama.rstrip("/")


def _chat_urls(base: str) -> list[str]:
    """Candidate OpenAI chat-completion URLs for a configured base address."""
    base = (base or "").strip().rstrip("/")
    if not base:
        return []
    urls: list[str] = []
    if base.endswith("/chat/completions"):
        urls.append(base)
    else:
        urls.append(f"{base}/chat/completions")
        if not base.endswith("/v1"):
            urls.append(f"{base}/v1/chat/completions")
    return list(dict.fromkeys(urls))


def complete(prompt: str, timeout: float | None = None) -> str | None:
    """Return a local completion, or None when no studio is reachable."""
    timeout = settings.llm_timeout if timeout is None else timeout
    base, ollama = _settings_urls()
    text = _openai_compat(base, prompt, timeout)
    if text:
        return text
    return _ollama(ollama, prompt, timeout)


def _openai_compat(base: str, prompt: str, timeout: float) -> str | None:
    if not base:
        return None
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    payload = {
        "model": "local",
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": "You are T.I.M., the Telemetry and Interface Module."},
            {"role": "user", "content": prompt},
        ],
    }
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
        return data["choices"][0]["message"]["content"].strip()
    except Exception:
        return None


def _ollama(base: str, prompt: str, timeout: float) -> str | None:
    if not base:
        return None
    try:
        with httpx.Client(timeout=timeout) as client:
            tags = client.get(f"{base}/api/tags")
            model = "llama3.2"
            if tags.status_code == 200:
                models = tags.json().get("models") or []
                if models:
                    model = models[0].get("name") or model
            response = client.post(
                f"{base}/api/generate",
                json={"model": model, "prompt": prompt, "stream": False},
            )
            response.raise_for_status()
            return (response.json().get("response") or "").strip() or None
    except Exception:
        return None


class OpenAIStreamParser:
    """Incremental parser for OpenAI-compatible chat completion streams.

    Feed one SSE line at a time; each call returns the events that line unlocks:
      {"type": "token", "text": "..."}
      {"type": "tool_call", "index": 0, "id": "...", "name": "...", "arguments": "..."}
    Call ``close()`` at the end to collect pending tool calls.
    """

    def __init__(self) -> None:
        self.pending: dict[int, dict[str, Any]] = {}

    def feed(self, raw: str | None) -> list[dict]:
        events: list[dict] = []
        line = (raw or "").strip()
        if not line.startswith("data:"):
            return events
        data = line[5:].strip()
        if not data or data == "[DONE]":
            return events
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            return events
        if not isinstance(payload, dict):
            return events
        for choice in payload.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta") or choice.get("message") or {}
            content = delta.get("content")
            if isinstance(content, str) and content:
                events.append({"type": "token", "text": content})
            for call in delta.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                try:
                    index = int(call.get("index", 0) or 0)
                except (TypeError, ValueError):
                    index = 0
                slot = self.pending.setdefault(index, {"id": None, "name": "", "arguments": ""})
                if call.get("id"):
                    slot["id"] = call["id"]
                function = call.get("function") or {}
                name = function.get("name")
                if isinstance(name, str) and name:
                    slot["name"] += name
                arguments = function.get("arguments")
                if isinstance(arguments, str):
                    slot["arguments"] += arguments
                elif isinstance(arguments, (dict, list)):
                    slot["arguments"] += json.dumps(arguments)
        return events

    def close(self) -> list[dict]:
        events = [
            {"type": "tool_call", "index": index, **self.pending[index]}
            for index in sorted(self.pending)
        ]
        self.pending.clear()
        return events


class OllamaStreamParser:
    """Incremental parser for native Ollama ``/api/chat`` streams."""

    def __init__(self) -> None:
        self._call_index = 0

    def feed(self, raw: str | None) -> list[dict]:
        events: list[dict] = []
        line = (raw or "").strip()
        if not line:
            return events
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            return events
        if not isinstance(payload, dict):
            return events
        message = payload.get("message") or {}
        content = message.get("content")
        if isinstance(content, str) and content:
            events.append({"type": "token", "text": content})
        elif isinstance(payload.get("response"), str) and payload["response"]:
            events.append({"type": "token", "text": payload["response"]})
        for call in message.get("tool_calls") or []:
            if not isinstance(call, dict):
                continue
            function = call.get("function") or {}
            arguments = function.get("arguments")
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments or {})
            events.append(
                {
                    "type": "tool_call",
                    "index": self._call_index,
                    "id": call.get("id"),
                    "name": function.get("name") or "",
                    "arguments": arguments,
                }
            )
            self._call_index += 1
        return events

    def close(self) -> list[dict]:
        return []


def parse_openai_stream(lines: list[str] | tuple[str, ...]) -> list[dict]:
    """Parse a whole OpenAI-compatible SSE stream. Pure helper for tests."""
    parser = OpenAIStreamParser()
    events: list[dict] = []
    for line in lines:
        events.extend(parser.feed(line))
    events.extend(parser.close())
    return events


def parse_ollama_stream(lines: list[str] | tuple[str, ...]) -> list[dict]:
    parser = OllamaStreamParser()
    events: list[dict] = []
    for line in lines:
        events.extend(parser.feed(line))
    return events


def _events_from_json_body(body: bytes) -> list[dict]:
    """Handle a server that ignored stream=true and sent one JSON response."""
    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return []
    if not isinstance(payload, dict):
        return []
    parser = OpenAIStreamParser()
    events: list[dict] = []
    for choice in payload.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        message = choice.get("message") or {}
        content = message.get("content")
        if isinstance(content, str) and content:
            events.append({"type": "token", "text": content})
        for index, call in enumerate(message.get("tool_calls") or []):
            if not isinstance(call, dict):
                continue
            function = call.get("function") or {}
            arguments = function.get("arguments")
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments or {})
            events.append(
                {
                    "type": "tool_call",
                    "index": index,
                    "id": call.get("id"),
                    "name": function.get("name") or "",
                    "arguments": arguments,
                }
            )
    return events


async def stream_chat(
    messages: list[dict[str, Any]],
    *,
    temperature: float = 0.2,
    max_tokens: int | None = None,
    tools: list[dict[str, Any]] | None = None,
    timeout: float | None = None,
    model: str | None = None,
) -> AsyncIterator[dict]:
    """Stream chat events from the first reachable local LLM endpoint.

    Yields ``{"type": "token", "text": ...}`` as text arrives,
    ``{"type": "tool_call", ...}`` for assembled tool calls, and always ends
    with ``{"type": "done", "text": <full text>, "ok": <bool>}``. Never raises.
    """
    timeout = settings.llm_timeout if timeout is None else timeout
    base, ollama = _settings_urls()
    attempts: list[tuple[str, str]] = []
    for url in _chat_urls(base):
        attempts.append(("openai", url))
    for url in _chat_urls(ollama):
        attempts.append(("openai", url))
    if ollama:
        attempts.append(("ollama", ollama))

    for kind, url in attempts:
        text_parts: list[str] = []
        got_tool_call = False
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                if kind == "openai":
                    payload: dict[str, Any] = {
                        "model": model or "local",
                        "temperature": temperature,
                        "stream": True,
                        "messages": messages,
                    }
                    if max_tokens:
                        payload["max_tokens"] = max_tokens
                    if tools:
                        payload["tools"] = tools
                        payload["tool_choice"] = "auto"
                    async with client.stream("POST", url, json=payload) as response:
                        if response.status_code != 200:
                            continue
                        content_type = (response.headers.get("content-type") or "").lower()
                        if "text/event-stream" not in content_type and "json" in content_type and "event-stream" not in content_type:
                            # Some servers ignore stream=true and answer with one JSON body.
                            events = _events_from_json_body(await response.aread())
                            for event in events:
                                if event["type"] == "token":
                                    text_parts.append(event["text"])
                                elif event["type"] == "tool_call":
                                    got_tool_call = True
                                yield event
                        else:
                            parser = OpenAIStreamParser()
                            async for line in response.aiter_lines():
                                for event in parser.feed(line):
                                    if event["type"] == "token":
                                        text_parts.append(event["text"])
                                    elif event["type"] == "tool_call":
                                        got_tool_call = True
                                    yield event
                            for event in parser.close():
                                got_tool_call = True
                                yield event
                        full = "".join(text_parts)
                        yield {"type": "done", "text": full, "ok": bool(full.strip()) or got_tool_call}
                        return
                else:
                    model_name = model
                    if not model_name:
                        try:
                            tags = await client.get(f"{url}/api/tags")
                            if tags.status_code == 200:
                                models = tags.json().get("models") or []
                                if models:
                                    model_name = models[0].get("name")
                        except Exception:
                            pass
                    payload = {
                        "model": model_name or "llama3.2",
                        "messages": messages,
                        "stream": True,
                    }
                    if tools:
                        payload["tools"] = tools
                    async with client.stream("POST", f"{url}/api/chat", json=payload) as response:
                        if response.status_code != 200:
                            continue
                        parser = OllamaStreamParser()
                        async for line in response.aiter_lines():
                            for event in parser.feed(line):
                                if event["type"] == "token":
                                    text_parts.append(event["text"])
                                elif event["type"] == "tool_call":
                                    got_tool_call = True
                                yield event
                        full = "".join(text_parts)
                        yield {"type": "done", "text": full, "ok": bool(full.strip()) or got_tool_call}
                        return
        except Exception:
            continue
    yield {"type": "done", "text": "", "ok": False}


async def chat_with_tools(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    temperature: float = 0.2,
    max_tokens: int | None = None,
    timeout: float | None = None,
) -> dict:
    """Collect a streamed chat answer and any structured tool calls."""
    text_parts: list[str] = []
    tool_calls: list[dict] = []
    ok = False
    async for event in stream_chat(
        messages,
        temperature=temperature,
        max_tokens=max_tokens,
        tools=tools,
        timeout=timeout,
    ):
        if event["type"] == "token":
            text_parts.append(event["text"])
        elif event["type"] == "tool_call":
            tool_calls.append(event)
        elif event["type"] == "done":
            ok = bool(event.get("ok"))
    return {"content": "".join(text_parts), "tool_calls": tool_calls, "ok": ok}
