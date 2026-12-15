"""Telemetry and Interface Module (T.I.M.) — vehicle profiles."""

from __future__ import annotations


def profile_text(vehicle: dict | None, device: dict | None = None) -> str:
    if not vehicle and not device:
        return "No vehicle profile is stored."
    year = (vehicle or {}).get("year") or (device or {}).get("year") or ""
    make = (vehicle or {}).get("make") or (device or {}).get("make") or ""
    model = (vehicle or {}).get("model") or (device or {}).get("model") or ""
    engine = (vehicle or {}).get("engine_code") or (device or {}).get("engine_code") or ""
    vin = (vehicle or {}).get("vin") or ""
    extra = (vehicle or {}).get("profile") or {}
    bits = [bit for bit in (str(year), make, model, engine) if bit]
    text = " ".join(bits) or "Unspecified equipment"
    if vin:
        text += f", VIN {vin}"
    if extra:
        details = ", ".join(f"{key} {value}" for key, value in extra.items())
        text += f". {details}"
    return text
