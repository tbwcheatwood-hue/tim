"""Optional Honda-enhanced provider.

HondaDiagnosticSuite is GPL-3.0-or-later and is not part of this repository.
T.I.M. talks to it only through a separately installed program that the user
supplies, and only over a documented, line-based JSON contract:

    T.I.M.  -> {"op": "describe"}
    bridge  <- {"ok": true, "api": "tim-honda-provider/1", "read_only": true,
                "provider": {"id": "...", "version": "...", "transports": [...]}}
    T.I.M.  -> {"op": "scan", "timeout_ms": 8000}
    bridge  <- {"ok": true, "modules": [ ... ]}

No other argument is passed, nothing is scraped from a screen, and an operation
that is not a read is refused here before a byte leaves T.I.M. A bridge that
does not declare ``read_only: true`` is rejected in the handshake.
"""

from __future__ import annotations

import json
import os
import selectors
import shutil
import subprocess
import time
from typing import Any, BinaryIO

from app.services.providers.contract import (
    ProviderInfo,
    ProviderUnavailable,
    Request,
    guard,
)

BRIDGE_API = "tim-honda-provider/1"
HANDSHAKE_TIMEOUT_S = 4.0
MAX_REPLY_BYTES = 8 * 1024 * 1024
MODULE_STATES = {"answered", "refused", "timeout", "not_queried", "unsupported"}


def validate_modules(raw: Any) -> list[dict]:
    """Accepts only the documented module shape, and only defensive fields."""
    if not isinstance(raw, list):
        raise ProviderUnavailable("The Honda bridge did not return a module list")
    modules = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()[:64]
        name = str(item.get("name") or key).strip()[:120]
        state = str(item.get("state") or "").strip().lower()
        if not key or state not in MODULE_STATES:
            raise ProviderUnavailable(f"The Honda bridge sent an unusable module entry: {item!r}"[:300])
        dtcs = item.get("dtcs") if isinstance(item.get("dtcs"), dict) else {}
        modules.append(
            {
                "key": key,
                "name": name,
                "state": state,
                "source": "honda-enhanced",
                "detail": str(item.get("detail") or "")[:500],
                "latency_ms": item.get("latency_ms") if isinstance(item.get("latency_ms"), int) else None,
                "dtcs": {
                    "stored": _codes(dtcs.get("stored"), "stored"),
                    "pending": _codes(dtcs.get("pending"), "pending"),
                    "permanent": _codes(dtcs.get("permanent"), "permanent"),
                },
                "readiness": item.get("readiness") if isinstance(item.get("readiness"), dict) else None,
                "freeze": item.get("freeze") if isinstance(item.get("freeze"), list) else None,
            }
        )
    if not modules:
        raise ProviderUnavailable("The Honda bridge returned no modules")
    return modules


def _codes(items: Any, status: str) -> list[dict]:
    out = []
    for item in items or []:
        if not isinstance(item, dict) or not item.get("code"):
            continue
        out.append(
            {
                "code": str(item.get("code")).strip()[:16],
                "description": str(item.get("description") or "No description supplied")[:300],
                "status": status,
            }
        )
    return out


class HondaExternalProvider:
    """A thin JSON-lines client for the user's separately installed bridge."""

    def __init__(self, executable: str, device_id: int) -> None:
        self.device_id = int(device_id)
        self.executable = executable
        self.proc: subprocess.Popen | None = None
        self.info = ProviderInfo(
            id="honda-enhanced",
            label="Honda-enhanced (external)",
            source="honda-enhanced",
            state="absent",
            reason="The Honda provider is not installed.",
        )

    # -- process -------------------------------------------------------------

    def handshake(self) -> ProviderInfo:
        path = shutil.which(self.executable) if not self.executable.startswith("/") else self.executable
        if not path:
            self.info = ProviderInfo(
                id="honda-enhanced",
                label="Honda-enhanced (external)",
                source="honda-enhanced",
                state="absent",
                reason=f"No bridge program at {self.executable!r}.",
            )
            raise ProviderUnavailable(self.info.reason)
        try:
            self.proc = subprocess.Popen(
                [path],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
            reply = self._call({"op": "describe"}, HANDSHAKE_TIMEOUT_S)
        except (OSError, ProviderUnavailable) as exc:
            self.close()
            self.info = ProviderInfo(
                id="honda-enhanced",
                label="Honda-enhanced (external)",
                source="honda-enhanced",
                state="failed",
                reason=f"The bridge did not complete the handshake: {exc}",
            )
            raise ProviderUnavailable(self.info.reason) from exc
        if reply.get("api") != BRIDGE_API:
            self.close()
            self.info = ProviderInfo(
                id="honda-enhanced",
                label="Honda-enhanced (external)",
                source="honda-enhanced",
                state="failed",
                reason=f"The bridge speaks {reply.get('api')!r}, not {BRIDGE_API}.",
            )
            raise ProviderUnavailable(self.info.reason)
        if reply.get("read_only") is not True:
            self.close()
            self.info = ProviderInfo(
                id="honda-enhanced",
                label="Honda-enhanced (external)",
                source="honda-enhanced",
                state="failed",
                reason="The bridge does not declare read_only, so T.I.M. will not use it.",
            )
            raise ProviderUnavailable(self.info.reason)
        provider = reply.get("provider") if isinstance(reply.get("provider"), dict) else {}
        self.info = ProviderInfo(
            id="honda-enhanced",
            label=str(provider.get("label") or "Honda-enhanced (external)")[:80],
            source="honda-enhanced",
            version=str(provider.get("version") or "")[:40],
            transports=[str(t)[:32] for t in (provider.get("transports") or []) if isinstance(t, str)][:8],
            state="ready",
        )
        return self.info

    def _call(self, payload: dict, timeout_s: float) -> dict:
        guard(str(payload.get("op") or ""))
        if self.proc is None or self.proc.stdin is None or self.proc.stdout is None:
            raise ProviderUnavailable("The Honda bridge is not running.")
        line = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            self.proc.stdin.write(line)
            self.proc.stdin.flush()
        except OSError as exc:
            raise ProviderUnavailable(f"The Honda bridge closed its input: {exc}") from exc
        data = self._read_line(self.proc.stdout, timeout_s)
        try:
            reply = json.loads(data.decode("utf-8", "replace"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderUnavailable("The Honda bridge sent a line that is not JSON") from exc
        if not isinstance(reply, dict):
            raise ProviderUnavailable("The Honda bridge did not send an object")
        if reply.get("ok") is not True:
            raise ProviderUnavailable(str(reply.get("error") or "The Honda bridge reported a failure")[:300])
        return reply

    @staticmethod
    def _read_line(stream: BinaryIO, timeout_s: float) -> bytes:
        """Reads one line, but never longer than the timeout.

        A pipe read blocks until a byte arrives, so the descriptor is polled
        first. A bridge that is silent, or that writes half a line and stops,
        gets the same bounded answer instead of hanging the request thread.
        """
        deadline = time.monotonic() + timeout_s
        fd = stream.fileno()
        buf = b""
        sel = selectors.DefaultSelector()
        sel.register(fd, selectors.EVENT_READ)
        try:
            while time.monotonic() < deadline:
                newline = buf.find(b"\n")
                if newline >= 0:
                    return buf[: newline + 1]
                if len(buf) > MAX_REPLY_BYTES:
                    raise ProviderUnavailable("The Honda bridge reply is too large")
                remaining = max(0.0, deadline - time.monotonic())
                if not sel.select(min(remaining, 0.2)):
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    raise ProviderUnavailable("The Honda bridge exited")
                buf += chunk
        finally:
            sel.close()
        raise ProviderUnavailable(f"The Honda bridge did not answer within {timeout_s:.1f} s")

    # -- provider contract ---------------------------------------------------

    def describe(self) -> ProviderInfo:
        return self.info

    def scan(self, request: Request) -> list[dict]:
        guard(request.op)
        reply = self._call({"op": "scan", "timeout_ms": int(request.timeout_ms)}, request.timeout_ms / 1000 + 1.0)
        return validate_modules(reply.get("modules"))

    def read(self, request: Request) -> dict:
        guard(request.op)
        reply = self._call(request.as_dict(), request.timeout_ms / 1000 + 1.0)
        return {key: value for key, value in reply.items() if key not in {"ok", "api"}}

    def cancel(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        self.close()

    def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
