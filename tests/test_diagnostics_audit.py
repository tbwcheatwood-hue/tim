"""Regression tests for the Diagnose payload.

Every case here is a way the screen could lie about the car: a missing value
scored as inside a limit, a zero confirmed count thrown away, an ECU that never
reported a monitor called "ready", or a silent adapter turned into a clean bill
of health.
"""

from __future__ import annotations

from app.services.diagnose_rules import KNOWN_UNITS
from app.services.diagnose_service import classify_codes, diagnostics_payload, mode06, readiness
from app.services.obd_catalog import PID_CATALOG, format_value


def mode06_row(**overrides) -> dict:
    row = {
        "obdmid": "01",
        "tid": "0A",
        "name": "Catalyst monitor",
        "unit": "%",
        "scale_id": 0x03,
        "value": 7.5,
        "min_limit": 5.0,
        "max_limit": 10.0,
    }
    row.update(overrides)
    return row


# ------------------------------------------------------------------ Mode 06 ----

def test_missing_mode06_value_is_not_a_pass():
    row = mode06({"mode06": [mode06_row(value=None)]})[0]
    assert row["result"] == "incomplete"
    assert "inside the ECU's limit" not in row["note"]
    assert row["near_limit"] is False


def test_missing_mode06_limits_are_not_a_pass():
    row = mode06({"mode06": [mode06_row(min_limit=None, max_limit=None)]})[0]
    assert row["result"] == "incomplete"
    assert "inside the ECU's limit" not in row["note"]


def test_zero_limits_are_an_unrun_test_not_a_failure():
    row = mode06({"mode06": [mode06_row(value=0.0, min_limit=0.0, max_limit=0.0)]})[0]
    assert row["result"] == "incomplete"
    assert row["near_limit"] is False


def test_unsupported_scale_is_unknown_not_scored():
    row = mode06({"mode06": [mode06_row(scale_id=0x77)]})[0]
    assert row["result"] == "unknown"
    assert row["trustworthy"] is False
    assert row["near_limit"] is False


def test_unknown_unit_is_unknown_not_scored():
    row = mode06({"mode06": [mode06_row(unit="furlongs")]})[0]
    assert row["result"] == "unknown"
    assert row["unit"] == "raw/unknown"


def test_a_real_pass_still_passes():
    row = mode06({"mode06": [mode06_row(value=7.5)]})[0]
    assert row["result"] == "pass"
    # 7.5 is not within 2 % of 5 or 10, so the near-limit flag must be off.
    assert row["near_limit"] is False
    assert "inside the ECU's limit" in row["note"]


def test_a_pass_near_a_limit_is_flagged():
    row = mode06({"mode06": [mode06_row(value=9.9)]})[0]
    assert row["result"] == "pass"
    assert row["near_limit"] is True


# ------------------------------------------------------------- readiness ----

def test_unsupported_monitor_is_never_ready():
    payload = readiness(
        {
            "readiness": {
                "ignition": "spark",
                "monitors": {"catalyst": {"supported": False, "complete": True}},
            }
        }
    )
    catalyst = next(row for row in payload["monitors"] if row["id"] == "catalyst")
    assert catalyst["state"] == "not_supported"
    assert payload["ready_count"] == 0


def test_no_supported_monitor_is_not_a_clean_report():
    payload = readiness({"readiness": {"ignition": "spark", "monitors": {}}})
    assert payload["ready_count"] == 0
    assert payload["not_ready_count"] == 0
    assert "finished running" not in payload["summary"]


def test_only_unsupported_monitors_is_not_a_clean_report():
    payload = readiness(
        {"readiness": {"ignition": "spark", "monitors": {"catalyst": {"supported": False}}}}
    )
    assert payload["ready_count"] == 0
    assert "finished running" not in payload["summary"]
    assert "no supported monitor" in payload["summary"]


def test_missing_readiness_block_says_so():
    payload = readiness({})
    assert payload["monitors"]
    assert all(row["state"] == "not_supported" for row in payload["monitors"])
    assert "did not report" in payload["summary"]


# ----------------------------------------------------------------- codes ----

def test_zero_confirmed_count_from_the_ecu_is_kept():
    codes = classify_codes(
        {
            "mil": False,
            "confirmed_count": 0,
            "codes": {"stored": [{"code": "P0301"}], "pending": [], "permanent": []},
        }
    )
    assert codes["confirmed_count"] == 0


def test_timeout_is_never_no_faults():
    codes = classify_codes(
        {"mil": None, "confirmed_count": None, "codes": {"stored": [], "pending": [], "permanent": []}}
    )
    assert codes["mil"] is None
    assert codes["active_count"] == 0
    assert "no faults" not in codes["note"].lower()
    assert "did not report" in codes["note"]


def test_stored_code_without_lamp_is_history_not_active():
    codes = classify_codes(
        {"mil": False, "codes": {"stored": [{"code": "P0301"}], "pending": [], "permanent": []}}
    )
    assert codes["stored"][0]["in_mil"] is False
    assert codes["active_count"] == 0


def test_lamp_on_marks_stored_codes_active():
    codes = classify_codes(
        {"mil": True, "confirmed_count": 1, "codes": {"stored": [{"code": "P0301"}], "pending": [], "permanent": []}}
    )
    assert codes["stored"][0]["in_mil"] is True
    assert codes["active_count"] == 1


def test_no_freeze_frame_returns_nothing():
    from app.services.diagnose_service import freeze_frames

    assert freeze_frames({}) == []
    assert freeze_frames({"freeze_frame": None}) == []


# --------------------------------------------------------------- payload ----

def test_payload_without_a_session_says_no_session(monkeypatch):
    monkeypatch.setattr(
        "app.services.diagnose_service._session_source",
        lambda device_id: {
            "kind": "none",
            "adapter": {"name": "none", "protocol": None},
            "source": {},
            "error": None,
        },
    )
    payload = diagnostics_payload(7)
    assert payload["codes"]["mil"] is None
    assert payload["counts"]["active"] == 0
    assert any("No adapter session" in line for line in payload["limitations"])
    assert "no fault" not in " ".join(payload["limitations"]).lower()


# --------------------------------------------------------------- catalogue ----

def test_every_catalogue_unit_is_a_known_unit():
    for entry in PID_CATALOG:
        assert entry["unit"] in KNOWN_UNITS, entry["key"]


def test_missing_value_formats_as_a_dash():
    assert format_value("rpm", None) == "—"
    assert format_value("rpm", 0) == "0"
