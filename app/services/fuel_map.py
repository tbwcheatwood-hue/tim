"""Telemetry and Interface Module (T.I.M.) — fuel map lab.

One documented table format, one log format, and a deterministic analysis layer
that decides what may change and by how much. The language model may explain
what it sees and suggest regions to inspect, but it never supplies a number:
every proposed value here is computed from the imported definition, the
recorded samples and the tuner's own limits.

Nothing in this module can write to an ECU. It reads files, computes numbers and
writes rows in the local database.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import statistics
from typing import Any

from app import db

MAP_FORMAT = "tim-fuel-map/1"
LOG_FORMAT = "tim-fuel-log/1"

# The only editable table format in this release.
MAP_DOC = {
    "format": MAP_FORMAT,
    "fields": {
        "format": "must be tim-fuel-map/1",
        "name": "free text label",
        "calibration_id": "the calibration this table belongs to, e.g. 37820-P2A-A01",
        "ecu": "ECU family or part number, free text",
        "units": "engineering unit of every cell, e.g. ms",
        "value": "what the cells are, e.g. injector pulse width",
        "rpm_bins": "ascending list of RPM centres (columns)",
        "load_bins": "ascending list of load centres in percent (rows)",
        "cells": "rows x columns grid of numbers, rows follow load_bins",
        "limits": {
            "min": "lowest allowed cell value",
            "max": "highest allowed cell value",
            "max_delta_pct": "largest change one revision may make to a cell",
            "min_samples": "log samples a cell needs before an edit is allowed",
        },
    },
}

LOG_COLUMNS = ("rpm", "load_pct", "stft_pct", "ltft_pct", "map_kpa", "o2_v", "calibration")

DEFAULT_MIN_SAMPLES = 12
TRIM_NOISE_PCT = 6.0
TRIM_DEADBAND_PCT = 0.5
SENSOR_CONFLICT_PCT = 3.0

DISCLAIMER = (
    "This draft is a review copy for a qualified tuner. It is not a safe-to-flash "
    "calibration, it is not a validated tune, and T.I.M. never writes to the ECU. "
    "Emissions controls, readiness monitors and fault reporting are untouched."
)


# ------------------------------------------------------------------ import ----

def parse_definition(raw: bytes, fallback_name: str = "") -> dict:
    """Validates an imported map file and returns the normalised definition."""
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"The map file is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("The map file must hold a JSON object")
    fmt = str(data.get("format") or "").strip()
    if fmt != MAP_FORMAT:
        raise ValueError(f"The map format must be {MAP_FORMAT}")
    calibration = str(data.get("calibration_id") or "").strip()
    if not calibration:
        raise ValueError("The map needs a calibration_id")
    units = str(data.get("units") or "").strip()
    if not units:
        raise ValueError("The map needs units for its cells")
    rpm_bins = _bins(data.get("rpm_bins"), "rpm_bins")
    load_bins = _bins(data.get("load_bins"), "load_bins")
    cells = data.get("cells")
    if not isinstance(cells, list) or len(cells) != len(load_bins):
        raise ValueError("cells must have one row per load_bins entry")
    grid: list[list[float]] = []
    for row_index, row in enumerate(cells):
        if not isinstance(row, list) or len(row) != len(rpm_bins):
            raise ValueError(f"Cell row {row_index} must have one value per rpm_bins entry")
        clean = []
        for value in row:
            number = _number(value)
            if number is None:
                raise ValueError(f"Cell row {row_index} holds a value that is not a number")
            clean.append(number)
        grid.append(clean)
    limits = data.get("limits") if isinstance(data.get("limits"), dict) else {}
    definition = {
        "format": fmt,
        "name": str(data.get("name") or fallback_name or "Imported map").strip(),
        "calibration_id": calibration,
        "ecu": str(data.get("ecu") or "").strip(),
        "units": units,
        "value": str(data.get("value") or "").strip(),
        "rpm_bins": rpm_bins,
        "load_bins": load_bins,
        "cells": grid,
        "limits": {
            "min": _number(limits.get("min")),
            "max": _number(limits.get("max")),
            "max_delta_pct": _number(limits.get("max_delta_pct")),
            "min_samples": _number(limits.get("min_samples")),
        },
    }
    return definition


def definition_hash(definition: dict) -> str:
    canonical = json.dumps(definition, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def parse_log(raw: bytes) -> list[dict]:
    """CSV log with a header row. Unknown columns are ignored, missing ones are blank."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("The log must be UTF-8 text") from exc
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("The log has no header row")
    names = {name.strip().lower() for name in reader.fieldnames}
    if "rpm" not in names or "load_pct" not in names:
        raise ValueError("The log needs rpm and load_pct columns")
    samples: list[dict] = []
    for row in reader:
        clean = {str(key).strip().lower(): (value or "").strip() for key, value in row.items() if key}
        rpm = _number(clean.get("rpm"))
        load = _number(clean.get("load_pct"))
        if rpm is None or load is None:
            continue
        samples.append(
            {
                "rpm": rpm,
                "load_pct": load,
                "stft_pct": _number(clean.get("stft_pct")),
                "ltft_pct": _number(clean.get("ltft_pct")),
                "map_kpa": _number(clean.get("map_kpa")),
                "o2_v": _number(clean.get("o2_v")),
                "calibration": (clean.get("calibration") or "").strip() or None,
            }
        )
    if not samples:
        raise ValueError("The log holds no usable samples")
    return samples


# ------------------------------------------------------------------ helpers ----

def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _bins(raw: Any, label: str) -> list[float]:
    if not isinstance(raw, list) or len(raw) < 2:
        raise ValueError(f"{label} must hold at least two ascending numbers")
    out = []
    for value in raw:
        number = _number(value)
        if number is None:
            raise ValueError(f"{label} holds a value that is not a number")
        out.append(number)
    if any(b <= a for a, b in zip(out, out[1:])):
        raise ValueError(f"{label} must be strictly ascending")
    return out


def bin_index(bins: list[float], value: float) -> int | None:
    """Nearest bin centre, but only when the value is inside the table's span."""
    if not bins or value is None:
        return None
    low, high = bins[0], bins[-1]
    step = (high - low) / max(1, len(bins) - 1) if len(bins) > 1 else 1.0
    margin = step * 0.5
    if value < low - margin or value > high + margin:
        return None
    return min(range(len(bins)), key=lambda index: abs(bins[index] - value))


def coverage_grid(rpm_bins: list[float], load_bins: list[float], samples: list[dict]) -> list[list[int]]:
    grid = [[0 for _ in rpm_bins] for _ in load_bins]
    for sample in samples:
        row = bin_index(load_bins, sample.get("load_pct"))
        column = bin_index(rpm_bins, sample.get("rpm"))
        if row is None or column is None:
            continue
        grid[row][column] += 1
    return grid


def _sample_indices(rpm_bins, load_bins, samples) -> dict[str, list[int]]:
    buckets: dict[str, list[int]] = {}
    for index, sample in enumerate(samples):
        row = bin_index(load_bins, sample.get("load_pct"))
        column = bin_index(rpm_bins, sample.get("rpm"))
        if row is None or column is None:
            continue
        buckets.setdefault(f"{row}-{column}", []).append(index)
    return buckets


def _trim_stats(items: list[dict]) -> dict:
    stft = [item["stft_pct"] for item in items if item.get("stft_pct") is not None]
    ltft = [item["ltft_pct"] for item in items if item.get("ltft_pct") is not None]
    totals = [
        (item.get("stft_pct") or 0.0) + (item.get("ltft_pct") or 0.0)
        for item in items
        if item.get("stft_pct") is not None or item.get("ltft_pct") is not None
    ]
    return {
        "stft_mean": round(statistics.fmean(stft), 2) if stft else None,
        "ltft_mean": round(statistics.fmean(ltft), 2) if ltft else None,
        "total_trim_pct": round(statistics.fmean(totals), 2) if totals else None,
        "spread_pct": round(statistics.pstdev(totals), 2) if len(totals) > 1 else None,
        "trim_samples": len(totals),
    }


def _limits_ready(limits: dict) -> str | None:
    if limits.get("max_delta_pct") is None:
        return "The definition has no max_delta_pct limit, so no cell may change."
    if limits.get("min") is None or limits.get("max") is None:
        return "The definition has no min/max cell limits, so no cell may change."
    return None


def _calibration_problem(definition: dict, samples: list[dict]) -> str | None:
    reported = {sample.get("calibration") for sample in samples if sample.get("calibration")}
    if not reported:
        return None
    wrong = sorted(value for value in reported if value != definition.get("calibration_id"))
    if wrong:
        return (
            f"The log was recorded on calibration {', '.join(wrong)}, not "
            f"{definition.get('calibration_id')}. Edits are blocked."
        )
    return None


# ---------------------------------------------------------------- analysis ----

def analyse(definition: dict, samples: list[dict]) -> dict:
    """Deterministic per-cell proposal. Every number is computed here."""
    rpm_bins = definition["rpm_bins"]
    load_bins = definition["load_bins"]
    cells = definition["cells"]
    limits = definition.get("limits") or {}
    coverage = coverage_grid(rpm_bins, load_bins, samples)
    buckets = _sample_indices(rpm_bins, load_bins, samples)
    min_samples = int(limits.get("min_samples") or DEFAULT_MIN_SAMPLES)
    max_delta_pct = limits.get("max_delta_pct")
    low_limit = limits.get("min")
    high_limit = limits.get("max")

    blocked = _calibration_problem(definition, samples) or _limits_ready(limits)

    rows: list[dict] = []
    editable = held = 0
    for row_index, load in enumerate(load_bins):
        for column, rpm in enumerate(rpm_bins):
            baseline = float(cells[row_index][column])
            key = f"{row_index}-{column}"
            items = [samples[i] for i in buckets.get(key, [])]
            stats = _trim_stats(items)
            row = {
                "r": row_index,
                "c": column,
                "rpm": rpm,
                "load": load,
                "baseline": baseline,
                "proposed": baseline,
                "delta_pct": 0.0,
                "state": "held",
                "reason": "",
                "samples": coverage[row_index][column],
                "evidence": {
                    "stft_mean": stats["stft_mean"],
                    "ltft_mean": stats["ltft_mean"],
                    "total_trim_pct": stats["total_trim_pct"],
                    "agreement": _agreement(stats),
                    "window": _window(buckets.get(key, [])),
                },
            }
            reason = blocked or _cell_block(stats, coverage[row_index][column], min_samples)
            if reason:
                row["reason"] = reason
                rows.append(row)
                held += 1
                continue
            gain = float(stats["total_trim_pct"] or 0.0) / 100.0
            cap = float(max_delta_pct) / 100.0
            gain = max(-cap, min(cap, gain))
            proposed = baseline * (1.0 + gain)
            proposed = max(float(low_limit), min(float(high_limit), proposed))
            proposed = round(proposed, 4)
            delta = (proposed - baseline) / baseline * 100.0 if baseline else 0.0
            if abs(delta) < TRIM_DEADBAND_PCT:
                row["reason"] = (
                    f"Total trim {stats['total_trim_pct']:+.1f}% is inside the "
                    f"{TRIM_DEADBAND_PCT:.1f}% deadband; the cell stays as imported."
                )
                rows.append(row)
                held += 1
                continue
            row["proposed"] = proposed
            row["delta_pct"] = round(delta, 2)
            row["state"] = "proposed"
            row["reason"] = (
                f"{coverage[row_index][column]} samples at {int(rpm)} rpm / {load:g}% load show a "
                f"total trim of {stats['total_trim_pct']:+.1f}% (STFT {stats['stft_mean']}, "
                f"LTFT {stats['ltft_mean']}). The change is capped at {max_delta_pct}% and kept "
                f"inside {low_limit}–{high_limit} {definition['units']}."
            )
            rows.append(row)
            editable += 1

    return {
        "blocked_reason": blocked,
        "summary": {"cells": len(rows), "editable": editable, "held": held, "samples": len(samples)},
        "coverage": coverage,
        "cells": rows,
        "limits": {"min": low_limit, "max": high_limit, "max_delta_pct": max_delta_pct, "min_samples": min_samples},
    }


def _agreement(stats: dict) -> str:
    stft, ltft = stats["stft_mean"], stats["ltft_mean"]
    if stft is None or ltft is None:
        return "single-sensor"
    if stft * ltft < 0 and min(abs(stft), abs(ltft)) >= SENSOR_CONFLICT_PCT:
        return "conflict"
    return "ok"


def _window(indices: list[int]) -> str:
    if not indices:
        return "no rows"
    first, last = min(indices), max(indices)
    return f"rows {first + 1}-{last + 1}" if first != last else f"row {first + 1}"


def _cell_block(stats: dict, samples: int, min_samples: int) -> str | None:
    if samples < min_samples:
        return f"Only {samples} of {min_samples} required samples cover this cell."
    if stats["total_trim_pct"] is None:
        return "The log has no fuel trim for this cell."
    if _agreement(stats) == "conflict":
        return (
            f"Short and long trim disagree (STFT {stats['stft_mean']:+.1f}%, "
            f"LTFT {stats['ltft_mean']:+.1f}%); the cell is held."
        )
    if stats["spread_pct"] is not None and stats["spread_pct"] > TRIM_NOISE_PCT:
        return f"Trim spread is {stats['spread_pct']:.1f}%, above the {TRIM_NOISE_PCT:.0f}% noise limit."
    return None


# --------------------------------------------------------------- revisions ----

def _window_span(window: Any) -> tuple[int, int] | None:
    """Turns the evidence window ("rows 4-9", "row 2") into a row range."""
    match = re.fullmatch(r"rows?\s+(\d+)(?:\s*-\s*(\d+))?", str(window or "").strip().lower())
    if not match:
        return None
    first = int(match.group(1))
    last = int(match.group(2) or first)
    return (first - 1, last)


def sources_for_map(map_id: int, analysis: dict) -> list[dict]:
    """The logs whose rows produced a measured or decided cell.

    ``db.tune_samples`` concatenates every log of the map in id order, and each
    cell records the row window it used. A log that covers no measured cell is
    not evidence, so it is not listed.
    """
    logs = db.list_tune_logs(map_id)
    if not logs:
        return []
    spans: list[tuple[dict, int, int]] = []
    start = 0
    for log in logs:
        count = max(0, int(log.get("rows") or 0))
        spans.append((log, start, start + count))
        start += count
    used: set[int] = set()
    for cell in analysis.get("cells") or []:
        if int(cell.get("samples") or 0) <= 0:
            continue  # no measurement in this cell: no log can be blamed for it
        span = _window_span((cell.get("evidence") or {}).get("window"))
        if span is None:
            continue
        first, last = span
        for log, low, high in spans:
            if low < last and first < high:
                used.add(int(log["id"]))
    return [
        {
            "log_id": int(log["id"]),
            "filename": log.get("filename") or f"log {log['id']}",
            "rows": int(log.get("rows") or 0),
            "created_at": log.get("created_at"),
        }
        for log, _low, _high in spans
        if int(log["id"]) in used
    ]


def build_draft(definition: dict, analysis: dict, ai_note: str | None = None,
                sources: list[dict] | None = None) -> dict:
    if sources is not None:
        analysis = {**analysis, "sources": sources}
    cells = [list(row) for row in definition["cells"]]
    decisions: dict[str, dict] = {}
    for cell in analysis["cells"]:
        key = f"{cell['r']}-{cell['c']}"
        if cell["state"] == "proposed":
            cells[cell["r"]][cell["c"]] = cell["proposed"]
            decisions[key] = {
                "status": "proposed",
                "baseline": cell["baseline"],
                "proposed": cell["proposed"],
                "delta_pct": cell["delta_pct"],
                "reason": cell["reason"],
                "evidence": cell["evidence"],
                "samples": cell["samples"],
                "rpm": cell["rpm"],
                "load": cell["load"],
            }
        else:
            decisions[key] = {
                "status": "held",
                "baseline": cell["baseline"],
                "proposed": cell["baseline"],
                "delta_pct": 0.0,
                "reason": cell["reason"],
                "evidence": cell["evidence"],
                "samples": cell["samples"],
                "rpm": cell["rpm"],
                "load": cell["load"],
            }
    return {"cells": cells, "decisions": decisions, "analysis": analysis, "ai_note": ai_note}


def decide(revision: dict, baseline: list, r: int, c: int, action: str) -> tuple[list, dict, list]:
    """Applies accept / reject / undo to one cell and returns the new state."""
    action = (action or "").strip().lower()
    if action not in {"accept", "reject", "undo"}:
        raise ValueError("action must be accept, reject or undo")
    cells = [list(row) for row in revision["cells"]]
    decisions = dict(revision["decisions"])
    history = list(revision.get("history") or [])
    try:
        base_value = float(baseline[r][c])
    except (IndexError, TypeError, ValueError) as exc:
        raise ValueError("That cell is not inside the table") from exc
    key = f"{r}-{c}"
    decision = decisions.get(key)
    if decision is None:
        raise ValueError("That cell has no proposal to review")

    if action == "undo":
        for index in range(len(history) - 1, -1, -1):
            entry = history[index]
            if entry.get("key") == key:
                decisions[key] = entry["decision"]
                cells[r][c] = entry["cells_value"]
                del history[index]
                return cells, decisions, history
        raise ValueError("There is no earlier decision to undo for that cell")

    if action in {"accept", "reject"} and decision.get("status") == "held":
        # The rule layer refused to propose a value here (thin data, disagreeing
        # sensors, wrong calibration, missing limits). A reviewer cannot turn
        # that into an accepted change.
        raise ValueError(
            f"Cell {r},{c} was held: {decision.get('reason') or 'the evidence was not good enough'}"
        )

    history.append({"key": key, "decision": dict(decision), "cells_value": cells[r][c]})
    if action == "accept":
        decisions[key] = {**decision, "status": "accepted"}
        cells[r][c] = decision.get("proposed", base_value)
    else:
        decisions[key] = {**decision, "status": "rejected"}
        cells[r][c] = base_value
    return cells, decisions, history[-200:]


def export_payload(map_row: dict, revision: dict) -> dict:
    baseline = map_row["cells"]
    changes = []
    for row_index, row in enumerate(revision["cells"]):
        for column, value in enumerate(row):
            base = baseline[row_index][column]
            if abs(float(value) - float(base)) < 1e-9:
                continue
            decision = revision["decisions"].get(f"{row_index}-{column}") or {}
            changes.append(
                {
                    "r": row_index,
                    "c": column,
                    "rpm": map_row["rpm_bins"][column],
                    "load": map_row["load_bins"][row_index],
                    "old": base,
                    "new": value,
                    "delta_pct": round((float(value) - float(base)) / float(base) * 100.0, 2) if base else None,
                    "decision": decision.get("status"),
                    "evidence": decision.get("evidence"),
                    "reason": decision.get("reason"),
                }
            )
    lines = ["rpm,load_pct,old,new,delta_pct,decision"]
    for item in changes:
        lines.append(
            f"{item['rpm']},{item['load']},{item['old']},{item['new']},"
            f"{'' if item['delta_pct'] is None else item['delta_pct']},{item['decision'] or ''}"
        )
    return {
        "map_id": map_row["id"],
        "revision": revision["id"],
        "label": revision.get("label"),
        "calibration_id": map_row["calibration_id"],
        "ecu": map_row.get("ecu"),
        "units": map_row["units"],
        "baseline_sha256": map_row["sha256"],
        "changes": changes,
        "csv": "\n".join(lines),
        "disclaimer": DISCLAIMER,
    }


def plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")
