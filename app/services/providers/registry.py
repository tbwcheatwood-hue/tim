"""Chooses the provider for a vehicle and owns the adapter lease.

The generic provider is always available. The Honda provider is used only when
the user has installed a bridge and it completes the read-only handshake; if it
is absent or fails, the generic provider answers and the reason is shown, so
T.I.M. never stops working because an optional provider is missing.
"""

from __future__ import annotations

import threading

from app.config import settings
from app.services.extensions.obd import manager
from app.services.providers.contract import AdapterBusy, Provider, ProviderUnavailable, leases
from app.services.providers.generic import GenericOBDProvider
from app.services.providers.honda import HondaExternalProvider

_lock = threading.Lock()
_active: dict[int, Provider] = {}
_last_error: dict[int, str] = {}


def _adapter_key(device_id: int) -> str:
    session = manager.get(device_id)
    if session is None:
        return f"device-{device_id}"
    return str(getattr(session, "adapter_kind", None) or "elm327").lower()


def provider_for(device_id: int) -> Provider:
    """The provider that should answer for this vehicle right now."""
    device_id = int(device_id)
    with _lock:
        current = _active.get(device_id)
        if current is not None:
            return current
    path = (getattr(settings, "honda_provider", "") or "").strip()
    if path:
        candidate = HondaExternalProvider(path, device_id)
        try:
            candidate.handshake()
            leases.acquire(_adapter_key(device_id), f"honda:{device_id}")
            with _lock:
                _active[device_id] = candidate
                _last_error.pop(device_id, None)
            return candidate
        except (ProviderUnavailable, AdapterBusy) as exc:
            # A busy adapter or a failed handshake is not an error for the user:
            # the generic provider answers and the reason is shown.
            with _lock:
                _last_error[device_id] = (
                    f"The adapter is open in another process ({exc})" if isinstance(exc, AdapterBusy) else str(exc)
                )
            candidate.close()
    generic = GenericOBDProvider(device_id)
    with _lock:
        _active[device_id] = generic
    return generic


def switch(device_id: int) -> dict:
    """Cancel and release whatever holds the adapter, then start clean."""
    device_id = int(device_id)
    with _lock:
        provider = _active.pop(device_id, None)
    if provider is not None:
        try:
            provider.cancel()
        finally:
            provider.close()
    freed = leases.release(f"honda:{device_id}")
    return {"device_id": device_id, "released": freed, "provider": provider_for(device_id).describe().as_dict()}


def reset() -> None:
    """Drops every provider and lease. Used when a vehicle session ends."""
    with _lock:
        providers = list(_active.items())
        _active.clear()
        _last_error.clear()
    for device_id, provider in providers:
        try:
            provider.cancel()
        finally:
            provider.close()
        leases.release(f"honda:{device_id}")


def status(device_id: int) -> dict:
    """What providers exist for this vehicle, and what limits each one has."""
    device_id = int(device_id)
    configured = bool((getattr(settings, "honda_provider", "") or "").strip())
    active = provider_for(device_id)
    return {
        "device_id": device_id,
        "active": active.describe().as_dict(),
        "honda": {
            "configured": configured,
            "path": (getattr(settings, "honda_provider", "") or "").strip() or None,
            "state": "ready" if configured and active.describe().source == "honda-enhanced" else (
                "failed" if configured else "absent"
            ),
            "reason": _last_error.get(device_id)
            or (
                "No Honda bridge is configured. T.I.M. reads generic OBD-II only."
                if not configured
                else "The Honda bridge answered the handshake."
            ),
        },
        "leases": leases.held(),
    }
