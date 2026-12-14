"""Audit regressions: AI cancellation and the fuel-map review boundary."""

from __future__ import annotations

import threading

import pytest

from app.services import ai_manager, llm_client
from app.services import fuel_map as fm

RPM = [800, 1200, 1600, 2000]
LOAD = [20, 40, 60, 80]
CAL = "37820-P2A-A01"


def definition(limits=None) -> dict:
    return {
        "format": "tim-fuel-map/1",
        "name": "Audit map",
        "calibration_id": CAL,
        "ecu": "P2A",
        "units": "ms",
        "value": "injector pulse width",
        "rpm_bins": RPM,
        "load_bins": LOAD,
        "cells": [[round(7.0 + 0.5 * r + 0.05 * c, 2) for c in range(len(RPM))] for r in range(len(LOAD))],
        "limits": limits or {"min": 4.0, "max": 12.0, "max_delta_pct": 5.0, "min_samples": 5},
    }


def log_text(rows: int = 8, stft: float = 3.0, ltft: float = 5.0) -> str:
    lines = ["rpm,load_pct,stft_pct,ltft_pct,calibration"]
    for _ in range(rows):
        lines.append(f"800,20,{stft},{ltft},{CAL}")
    return "\n".join(lines) + "\n"


def draft(limits=None, text: str | None = None):
    base = definition(limits)
    samples = fm.parse_log((text or log_text()).encode())
    analysis = fm.analyse(base, samples)
    return base, analysis, fm.build_draft(base, analysis)


def test_held_cell_cannot_be_accepted():
    base, analysis, draft_doc = draft()
    held_key = next(key for key, value in draft_doc["decisions"].items() if value["status"] == "held")
    r, c = (int(part) for part in held_key.split("-"))
    with pytest.raises(ValueError, match="held"):
        fm.decide(draft_doc, base["cells"], r, c, "accept")


def test_held_cell_cannot_be_rejected_either():
    base, analysis, draft_doc = draft()
    held_key = next(key for key, value in draft_doc["decisions"].items() if value["status"] == "held")
    r, c = (int(part) for part in held_key.split("-"))
    with pytest.raises(ValueError):
        fm.decide(draft_doc, base["cells"], r, c, "reject")


def test_proposed_cell_still_reviews_and_undoes():
    base, analysis, draft_doc = draft()
    proposed = next(value for value in draft_doc["decisions"].values() if value["status"] == "proposed")
    key = next(key for key, value in draft_doc["decisions"].items() if value is proposed)
    r, c = (int(part) for part in key.split("-"))
    cells, decisions, history = fm.decide(draft_doc, base["cells"], r, c, "accept")
    assert decisions[key]["status"] == "accepted"
    assert cells[r][c] == proposed["proposed"]
    cells, decisions, history = fm.decide(
        {"cells": cells, "decisions": decisions, "history": history}, base["cells"], r, c, "undo"
    )
    assert decisions[key]["status"] == "proposed"
    assert cells[r][c] == proposed["proposed"]


def test_baseline_cells_are_not_touched_by_review():
    base = definition()
    before = [list(row) for row in base["cells"]]
    analysis = fm.analyse(base, fm.parse_log(log_text().encode()))
    draft_doc = fm.build_draft(base, analysis)
    proposed = next(value for value in draft_doc["decisions"].values() if value["status"] == "proposed")
    key = next(key for key, value in draft_doc["decisions"].items() if value is proposed)
    r, c = (int(part) for part in key.split("-"))
    fm.decide(draft_doc, base["cells"], r, c, "accept")
    assert base["cells"] == before


def test_missing_limits_block_the_draft():
    base, analysis, draft_doc = draft(limits={"min": None, "max": None, "max_delta_pct": None, "min_samples": 5})
    assert analysis["blocked_reason"]
    assert all(value["status"] == "held" for value in draft_doc["decisions"].values())


def test_wrong_calibration_blocks_the_draft():
    text = log_text().replace(CAL, "37820-P2A-B02")
    base, analysis, draft_doc = draft(text=text)
    assert analysis["blocked_reason"]
    assert all(value["status"] == "held" for value in draft_doc["decisions"].values())


def test_export_never_claims_a_safe_tune():
    base = definition()
    analysis = fm.analyse(base, fm.parse_log(log_text().encode()))
    revision = {"id": 1, "label": "audit", **fm.build_draft(base, analysis)}
    row = {"id": 1, "cells": base["cells"], "rpm_bins": RPM, "load_bins": LOAD,
           "units": "ms", "calibration_id": CAL, "sha256": "abc", "ecu": "P2A"}
    export = fm.export_payload(row, revision)
    assert "safe-to-flash" in export["disclaimer"]
    assert "safe to flash" not in export["disclaimer"].lower()
    assert export["baseline_sha256"] == "abc"


def test_ask_returns_none_when_already_cancelled(monkeypatch):
    def explode(*args, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("the model was called after a cancel")

    monkeypatch.setattr(llm_client, "complete", explode)
    cancel = threading.Event()
    cancel.set()
    assert ai_manager.ask("What is the trim?", "context", cancel=cancel) is None


def test_complete_stops_between_endpoints_when_cancelled(monkeypatch):
    calls = []
    monkeypatch.setattr(llm_client, "healthy_endpoints", lambda: [
        {"name": "one", "base_url": "http://127.0.0.1:9", "kind": "openai"},
        {"name": "two", "base_url": "http://127.0.0.1:9", "kind": "openai"},
    ])

    def fake(base, prompt, timeout):
        calls.append(base)
        cancel.set()
        return None

    cancel = threading.Event()
    monkeypatch.setattr(llm_client, "_complete_openai", fake)
    monkeypatch.setattr(llm_client.time, "sleep", lambda seconds: None)
    assert llm_client.complete("prompt", timeout=0.1, cancel=cancel) is None
    assert len(calls) == 1


def test_zero_timeout_never_calls_a_model(monkeypatch):
    def explode(*args, **kwargs):  # pragma: no cover
        raise AssertionError("a zero timeout must not call a model")

    monkeypatch.setattr(llm_client, "healthy_endpoints", explode)
    assert llm_client.complete("prompt", timeout=0) is None
