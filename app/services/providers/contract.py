"""Telemetry and Interface Module (T.I.M.) — vehicle provider contract.

A provider is the only thing allowed to talk to a vehicle. T.I.M. holds the
contract, not the protocol: the generic OBD-II provider in this repository and
an optional, separately installed Honda provider both answer the same calls.

Two rules live here because they must hold for every provider:

* read-only — a request whose operation is not one of READ_OPS is refused
  before any provider sees it, so no clear, test, relearn, security access,
  flash or arbitrary bus command can cross the boundary;
* one owner per adapter — a physical adapter is leased to one process at a
  time, and a provider switch cancels, releases and reconnects in that order.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Protocol

CONTRACT_VERSION = "tim-vehicle-provider/1"

# The complete set of operations T.I.M. may ask for. Anything else is refused.
READ_OPS = frozenset(
    {
        "describe",
        "scan",
        "read_dtcs",
        "read_live",
        "read_freeze",
        "read_readiness",
        "read_vin",
    }
)

# Defence in depth: even a typo that lands inside READ_OPS' neighbourhood cannot
# carry one of these words into a provider.
WRITE_MARKERS = (
    "clear",
    "erase",
    "write",
    "actuate",
    "reset",
    "relearn",
    "learn",
    "security",
    "seed",
    "key",
    "flash",
    "program",
    "download",
    "mode04",
    "mode_04",
    "service34",
    "service36",
    "service37",
)


class ReadOnlyViolation(RuntimeError):
    """A caller tried to send an operation that can change the vehicle."""


class AdapterBusy(RuntimeError):
    """Another owner holds the physical adapter."""


class ProviderUnavailable(RuntimeError):
    """The provider is not installed, refused the handshake or failed."""


@dataclass(frozen=True)
class Request:
    op: str
    key: str | None = None
    timeout_ms: int = 3000

    def __post_init__(self) -> None:
        guard(self.op)

    def as_dict(self) -> dict[str, Any]:
        return {"op": self.op, "key": self.key, "timeout_ms": int(self.timeout_ms)}


def guard(op: str) -> None:
    """Refuses anything that is not a read. Runs before a provider is called."""
    name = str(op or "").strip().lower()
    if name not in READ_OPS:
        raise ReadOnlyViolation(f"{op!r} is not a read operation; T.I.M. is read-only")
    if any(marker in name for marker in WRITE_MARKERS):
        raise ReadOnlyViolation(f"{op!r} tries to change the vehicle; T.I.M. is read-only")


@dataclass
class ProviderInfo:
    id: str
    label: str
    source: str  # "generic-obd" or "honda-enhanced"
    version: str = ""
    transports: list[str] = field(default_factory=list)
    read_only: bool = True
    state: str = "ready"  # ready | absent | failed
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "source": self.source,
            "version": self.version,
            "transports": list(self.transports),
            "read_only": self.read_only,
            "state": self.state,
            "reason": self.reason,
        }


class Provider(Protocol):
    info: ProviderInfo

    def describe(self) -> ProviderInfo: ...

    def scan(self, request: Request) -> list[dict]: ...

    def read(self, request: Request) -> dict: ...

    def cancel(self) -> None: ...

    def close(self) -> None: ...


class AdapterLeases:
    """One process at a time per physical adapter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: dict[str, str] = {}

    def acquire(self, adapter: str, owner: str) -> None:
        key = (adapter or "default").strip().lower()
        with self._lock:
            current = self._held.get(key)
            if current and current != owner:
                raise AdapterBusy(f"{key} is already open in {current}")
            self._held[key] = owner

    def release(self, owner: str) -> list[str]:
        with self._lock:
            freed = [key for key, held in self._held.items() if held == owner]
            for key in freed:
                del self._held[key]
            return freed

    def owner(self, adapter: str) -> str | None:
        return self._held.get((adapter or "default").strip().lower())

    def held(self) -> dict[str, str]:
        with self._lock:
            return dict(self._held)


leases = AdapterLeases()
