"""Vehicle providers: generic OBD-II plus an optional external Honda bridge."""

from app.services.providers.contract import (
    AdapterBusy,
    ProviderUnavailable,
    ReadOnlyViolation,
    Request,
    guard,
    leases,
)
from app.services.providers.generic import GenericOBDProvider
from app.services.providers.honda import HondaExternalProvider
from app.services.providers.registry import provider_for, status, switch

__all__ = [
    "AdapterBusy",
    "ProviderUnavailable",
    "ReadOnlyViolation",
    "Request",
    "guard",
    "leases",
    "GenericOBDProvider",
    "HondaExternalProvider",
    "provider_for",
    "status",
    "switch",
]
