"""Telemetry and Interface Module (T.I.M.) — local LLM client (LM Studio or Ollama)."""

from __future__ import annotations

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
