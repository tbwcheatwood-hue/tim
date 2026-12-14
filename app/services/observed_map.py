"""Observed engine map: what the car actually reported, on an RPM/load grid.

This is measured coverage, not a stored fuel table. Nothing here guesses a
calibration value; an empty cell stays empty.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app import db

RPM_BINS = [800, 1200, 1600, 2000, 2400, 2800, 3200, 3600, 4000, 4400, 4800, 5200, 5600, 6000, 6400, 6800]
LOAD_BINS = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]

NOTE = (
    "Measured coverage from recorded signals. This is not a stored fuel table, "
    "and it is not the Fuel Map Lab: nothing here edits a calibration."
)

LABELS = {
    "rpm": ("Engine speed", "rpm"),
    "load_pct": ("Calculated load", "%"),
    "map_kpa": ("Intake manifold pressure", "kPa"),
    "maf_gs": ("MAF air flow", "g/s"),
    "throttle_pct": ("Throttle position", "%"),
    "coolant_temp_c": ("Coolant temperature", "C"),
    "stft_b1": ("Short-term fuel trim bank 1", "%"),
    "ltft_b1": ("Long-term fuel trim bank 1", "%"),
    "timing_advance_deg": ("Timing advance", "deg"),
    "vehicle_speed_kph": ("Vehicle speed", "km/h"),
    "misfire_count": ("Misfire count", "count"),
}


def _bin(bins: list[float], value: float) -> int | None:
    if value is None:
        return None
    step = (bins[-1] - bins[0]) / max(1, len(bins) - 1)
    if value < bins[0] - step / 2 or value > bins[-1] + step / 2:
        return None
    return min(range(len(bins)), key=lambda index: abs(bins[index] - value))


def _stamp(value) -> datetime | None:
    text = str(value or "").strip().replace("Z", "+00:00")
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _cutoff(days: int | None) -> datetime | None:
    """A rolling window in days, or None for all time."""
    try:
        number = int(days) if days is not None else 0
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return datetime.now(timezone.utc) - timedelta(days=number)


def _after(value, cutoff: datetime | None) -> bool:
    if cutoff is None:
        return True
    stamp = _stamp(value)
    # An undated row cannot be proven old, so it stays in the map.
    return stamp is None or stamp >= cutoff


def _rows_from_native(device_id: int, cutoff: datetime | None = None) -> tuple[list[dict], dict[str, str]]:
    """Pivots stored telemetry per session, keeping replay marked as replay."""
    samples: list[dict] = []
    units: dict[str, str] = {}
    for session in db.device_sample_sessions(device_id):
        if not _after(session.get("started_at"), cutoff):
            continue
        if session.get("source_mode") == "capture":
            # A capture replay copies the file's own samples, which the import
            # already puts in the "import" source. Counting them twice would
            # make one drive look like two.
            continue
        frames: dict[float, dict] = {}
        for row in db.session_samples(session["id"]):
            if row["value"] is None:
                continue
            key = str(row["pid"])
            units.setdefault(key, row.get("unit") or "")
            stamp = round(float(row["ts"]), 1)
            frame = frames.setdefault(stamp, {"t": stamp, "source": "replay" if session["source_mode"] == "replay" else "live"})
            frame[key] = float(row["value"])
        for frame in frames.values():
            if "rpm" not in frame or "load_pct" not in frame:
                continue
            samples.append(
                {
                    "t": frame["t"],
                    "rpm": frame["rpm"],
                    "load_pct": frame["load_pct"],
                    "signals": {k: v for k, v in frame.items() if k not in {"t", "source", "rpm", "load_pct"}},
                    "source": frame["source"],
                }
            )
    return samples, units


def _rows_from_imports(device_id: int, cutoff: datetime | None = None) -> list[dict]:
    frames = []
    for capture in db.list_captures(device_id):
        if capture["kind"] != "drive":
            continue
        # The drive time is the payload's created_at; the row's own timestamp is
        # only when the file was imported. An old drive must leave a 7-day window.
        if not _after(capture["payload"].get("created_at") or capture.get("created_at"), cutoff):
            continue
        for sample in capture["payload"].get("samples") or []:
            frames.append({**sample, "source": "import"})
    return frames


def build(device_id: int, signal: str = "rpm", days: int | None = None,
          sources: set[str] | None = None) -> dict:
    cutoff = _cutoff(days)
    native, units = _rows_from_native(device_id, cutoff)
    imported = _rows_from_imports(device_id, cutoff)
    samples = native + imported
    if sources:
        samples = [sample for sample in samples if sample["source"] in sources]

    counts: dict[str, int] = {}
    for sample in samples:
        for key in sample.get("signals") or {}:
            counts[key] = counts.get(key, 0) + 1
    counts.setdefault("rpm", 0)
    counts.setdefault("load_pct", 0)
    for sample in samples:
        counts["rpm"] += 1
        counts["load_pct"] += 1

    key = str(signal or "rpm").strip()
    available = sorted(counts, key=lambda name: (-counts[name], name))
    if key not in counts:
        key = "rpm"
    label, unit = LABELS.get(key, (key, units.get(key, "")))
    if key in units and units[key]:
        unit = units[key]

    grid: list[list[dict | None]] = []
    for load in LOAD_BINS:
        row: list[dict | None] = []
        for rpm in RPM_BINS:
            row.append(None)
        grid.append(row)

    used = 0
    for sample in samples:
        row_index = _bin(LOAD_BINS, sample["load_pct"])
        column = _bin(RPM_BINS, sample["rpm"])
        if row_index is None or column is None:
            continue
        if key == "rpm":
            value = sample["rpm"]
        elif key == "load_pct":
            value = sample["load_pct"]
        else:
            value = (sample.get("signals") or {}).get(key)
        if value is None:
            continue
        used += 1
        cell = grid[row_index][column]
        if cell is None:
            grid[row_index][column] = {"n": 1, "min": value, "max": value, "mean": value}
        else:
            cell["n"] += 1
            cell["min"] = min(cell["min"], value)
            cell["max"] = max(cell["max"], value)
            cell["mean"] = round(cell["mean"] + (value - cell["mean"]) / cell["n"], 3)

    times = [sample["t"] for sample in samples]
    covered = sum(1 for row in grid for cell in row if cell is not None)
    total_cells = len(grid) * len(RPM_BINS)
    return {
        "device_id": int(device_id),
        "signal": key,
        "signal_label": label,
        "unit": unit,
        "signals": [
            {
                "key": name,
                "label": LABELS.get(name, (name, ""))[0],
                "unit": units.get(name) or LABELS.get(name, ("", ""))[1],
                "samples": counts[name],
            }
            for name in available
        ],
        "rpm_bins": RPM_BINS,
        "load_bins": LOAD_BINS,
        "cells": grid,
        "samples": used,
        "sources": {
            "live": sum(1 for sample in samples if sample["source"] == "live"),
            "replay": sum(1 for sample in samples if sample["source"] == "replay"),
            "import": sum(1 for sample in samples if sample["source"] == "import"),
        },
        "window": {"from": min(times) if times else None, "to": max(times) if times else None},
        "coverage": {
            "cells": covered,
            "total": total_cells,
            "pct": round(covered / max(1, total_cells) * 100.0, 1),
        },
        "filters": {"days": days, "sources": sorted(sources) if sources else ["live", "replay", "import"]},
        "note": NOTE,
    }
