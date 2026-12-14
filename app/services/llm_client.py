"""Telemetry and Interface Module (T.I.M.) — resilient local LLM client.

The shop floor often runs LM Studio, Ollama, or a bare llama.cpp server on the
same box, in that order of preference. This module keeps an ordered endpoint
list, probes health with real latency, and fails over automatically so a dead
studio never blocks a diagnosis.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, AsyncIterator

import httpx

from app.config import settings

_RETRY_DELAYS = (0.15, 0.4)
_health: dict[str, Any] = {"probed_at": None, "endpoints": []}
_health_lock = threading.Lock()


def _stored() -> dict[str, str]:
    try:
        from app import db

        return db.all_settings()
    except Exception:
        return {}


def _clean_base(value: str | None) -> str:
    return (value or "").strip().rstrip("/")


def endpoints() -> list[dict]:
    """The ordered endpoint list, newest settings format first.

    ``llm_endpoints`` holds a JSON array of ``{name, base_url, kind}``. Without
    it, the legacy single-URL settings still work: LM Studio first, Ollama next.
    """
    stored = _stored()
    raw = (stored.get("llm_endpoints") or "").strip()
    found: list[dict] = []
    if raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            for index, item in enumerate(parsed):
                if not isinstance(item, dict):
                    continue
                base = _clean_base(item.get("base_url"))
                if not base:
                    continue
                kind = item.get("kind") if item.get("kind") in {"openai", "ollama"} else "openai"
                found.append(
                    {
                        "name": (item.get("name") or f"endpoint-{index + 1}").strip(),
                        "base_url": base,
                        "kind": kind,
                    }
                )
    if found:
        return found

    base = _clean_base(stored.get("llm_base_url")) or _clean_base(settings.llm_base_url)
    ollama = _clean_base(stored.get("ollama_url")) or _clean_base(settings.ollama_url)
    if base:
        found.append({"name": "LM Studio", "base_url": base, "kind": "openai"})
    if ollama:
        found.append({"name": "Ollama", "base_url": ollama, "kind": "ollama"})
    return found


def _health_probe(target: dict, timeout: float) -> dict:
    started = time.perf_counter()
    url = f"{target['base_url']}/models" if target["kind"] == "openai" else f"{target['base_url']}/api/tags"
    row = {
        "name": target["name"],
        "base_url": target["base_url"],
        "kind": target["kind"],
        "ok": False,
        "latency_ms": None,
        "detail": "",
    }
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.get(url)
        row["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        row["ok"] = response.status_code < 500
        row["detail"] = f"HTTP {response.status_code}"
    except Exception as exc:  # noqa: BLE001 -- a probe reports, it never raises
        row["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        row["detail"] = exc.__class__.__name__
    return row


def probe_health(timeout: float = 0.5) -> list[dict]:
    """Probes every configured endpoint and caches the result for the UI."""
    rows = [_health_probe(target, timeout) for target in endpoints()]
    with _health_lock:
        _health["endpoints"] = rows
        _health["probed_at"] = time.time()
    return rows


def last_health() -> dict:
    with _health_lock:
        return {
            "probed_at": _health["probed_at"],
            "endpoints": [dict(row) for row in _health["endpoints"]],
        }


def healthy_endpoints(max_age: float = 60.0) -> list[dict]:
    """Configured endpoints, with recently probed dead ones pushed to the back."""
    configured = endpoints()
    with _health_lock:
        cached = [dict(row) for row in (_health.get("endpoints") or [])]
        probed_at = _health.get("probed_at")
    if not cached or probed_at is None or (time.time() - probed_at) > max_age:
        return configured
    ok_names = {row["name"] for row in cached if row["ok"]}
    alive = [target for target in configured if target["name"] in ok_names]
    dead = [target for target in configured if target["name"] not in ok_names]
    return alive + dead if alive else configured


def _ollama_model(base: str, timeout: float) -> str:
    try:
        with httpx.Client(timeout=timeout) as client:
            tags = client.get(f"{base}/api/tags")
            if tags.status_code == 200:
                models = tags.json().get("models") or []
                if models:
                    return models[0].get("name") or "llama3.2"
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        # No tag list means no preferred name; /api/generate still names one.
        return "llama3.2"
    return "llama3.2"


async def _ollama_model_async(base: str, timeout: float) -> str:
    """Async twin of ``_ollama_model``: the streaming path must not block."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            tags = await client.get(f"{base}/api/tags")
            if tags.status_code == 200:
                models = tags.json().get("models") or []
                if models:
                    return models[0].get("name") or "llama3.2"
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        return "llama3.2"
    return "llama3.2"


def _complete_openai(base: str, prompt: str, timeout: float) -> str | None:
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    payload = {
        "model": "local",
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": "You are T.I.M., the Telemetry and Interface Module."},
            {"role": "user", "content": prompt},
        ],
    }
    with httpx.Client(timeout=timeout) as client:
        response = client.post(url, json=payload)
        response.raise_for_status()
        data = response.json()
    return (data["choices"][0]["message"]["content"] or "").strip() or None


def _complete_ollama(base: str, prompt: str, timeout: float) -> str | None:
    model = _ollama_model(base, timeout)
    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            f"{base}/api/generate",
            json={"model": model, "prompt": prompt, "stream": False},
        )
        response.raise_for_status()
        return (response.json().get("response") or "").strip() or None


def _cancelled(cancel) -> bool:
    """True when the caller has withdrawn the request."""
    return bool(cancel is not None and getattr(cancel, "is_set", lambda: False)())


def complete(prompt: str, timeout: float | None = None, cancel=None) -> str | None:
    """Returns a local completion, or None when no endpoint answers.

    Order comes from settings. A refused connection moves to the next endpoint
    immediately (retrying cannot fix a closed port); a timeout or a 5xx gets one
    short exponential-backoff retry first. A withdrawable request stops before
    the next attempt, so a cancelled question never waits out the whole list.
    """
    timeout = settings.llm_timeout if timeout is None else timeout
    if timeout <= 0:
        return None
    for target in healthy_endpoints():
        if _cancelled(cancel):
            return None
        for attempt in range(len(_RETRY_DELAYS) + 1):
            if _cancelled(cancel):
                return None
            try:
                if target["kind"] == "openai":
                    text = _complete_openai(target["base_url"], prompt, timeout)
                else:
                    text = _complete_ollama(target["base_url"], prompt, timeout)
                if text:
                    return text
                break
            except httpx.ConnectError:
                break
            except Exception:
                if attempt >= len(_RETRY_DELAYS):
                    break
                time.sleep(_RETRY_DELAYS[attempt])
    return None


async def _stream_openai(
    target: dict, messages: list[dict], tools: list[dict] | None, timeout: float
) -> AsyncIterator[dict]:
    url = target["base_url"]
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"
    payload: dict[str, Any] = {
        "model": "local",
        "temperature": 0.1,
        "stream": True,
        "messages": messages,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    pending: dict[int, dict] = {}
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream("POST", url, json=payload) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data in {"[DONE]", ""}:
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                choice = (chunk.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if content:
                    yield {"delta": content}
                for position, call in enumerate(delta.get("tool_calls") or []):
                    index = int(call.get("index", position))
                    slot = pending.setdefault(index, {"id": None, "name": "", "arguments": ""})
                    if call.get("id"):
                        slot["id"] = call["id"]
                    function = call.get("function") or {}
                    if function.get("name"):
                        slot["name"] += function["name"]
                    if function.get("arguments"):
                        slot["arguments"] += function["arguments"]
    calls = [pending[key] for key in sorted(pending) if pending[key]["name"]]
    if calls:
        yield {
            "tool_calls": [
                {
                    "id": call["id"] or f"call_{index}",
                    "name": call["name"],
                    "arguments": call["arguments"] or "{}",
                }
                for index, call in enumerate(calls)
            ]
        }


async def _stream_ollama(
    target: dict, messages: list[dict], tools: list[dict] | None, timeout: float
) -> AsyncIterator[dict]:
    model = await _ollama_model_async(target["base_url"], timeout)
    payload: dict[str, Any] = {"model": model, "messages": messages, "stream": True}
    if tools:
        payload["tools"] = tools
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream("POST", f"{target['base_url']}/api/chat", json=payload) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                message = chunk.get("message") or {}
                if message.get("content"):
                    yield {"delta": message["content"]}
                raw_calls = message.get("tool_calls") or []
                if raw_calls:
                    calls = []
                    for index, call in enumerate(raw_calls):
                        function = call.get("function") or {}
                        arguments = function.get("arguments")
                        if isinstance(arguments, (dict, list)):
                            arguments = json.dumps(arguments)
                        calls.append(
                            {
                                "id": call.get("id") or f"call_{index}",
                                "name": function.get("name") or "",
                                "arguments": arguments or "{}",
                            }
                        )
                    yield {"tool_calls": calls}
                if chunk.get("done"):
                    break


async def stream_chat(
    messages: list[dict],
    tools: list[dict] | None = None,
    timeout: float | None = None,
    endpoint: str | None = None,
) -> AsyncIterator[dict]:
    """Streams deltas and tool calls from the first endpoint that answers.

    Yields ``{"delta": str}`` for text, ``{"tool_calls": [...]}`` once when the
    model asks for tools, and ``{"error": str}`` only when every endpoint fails
    before producing anything.
    """
    timeout = settings.llm_timeout if timeout is None else timeout
    targets = endpoints()
    if endpoint:
        chosen = [target for target in targets if endpoint in (target["name"], target["base_url"])]
        targets = chosen or targets
    errors: list[str] = []
    for target in targets:
        produced = False
        try:
            stream = (
                _stream_openai(target, messages, tools, timeout)
                if target["kind"] == "openai"
                else _stream_ollama(target, messages, tools, timeout)
            )
            async for chunk in stream:
                produced = True
                yield chunk
            return
        except Exception as exc:  # noqa: BLE001 -- failover, never crash the caller
            errors.append(f"{target['name']}: {exc.__class__.__name__}")
            if produced:
                yield {"error": f"{target['name']} stopped mid-answer"}
                return
    yield {"error": "; ".join(errors) or "No local model endpoint is configured"}
