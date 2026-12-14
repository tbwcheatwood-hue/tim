"""Provider-boundary regressions found in the audit.

Each test fails on the build before the fix it covers:

* a silent or half-written bridge reply must not hang T.I.M. (bounded timeout),
* a busy adapter must fall back to the generic provider, not raise,
* the generic provider must answer read_vin or say why it cannot,
* a closed bridge must fail cleanly and close twice without error.
"""

from __future__ import annotations

import json
import stat
import sys
import time
import textwrap

import pytest

from app.config import settings
from app.services.providers import ProviderUnavailable, Request, leases, registry
from app.services.providers.generic import GenericOBDProvider
from app.services.providers.honda import HondaExternalProvider

DESCRIBE = json.dumps(
    {
        "ok": True,
        "api": "tim-honda-provider/1",
        "read_only": True,
        "provider": {"id": "fake", "label": "Fake", "version": "1.0", "transports": ["elm327"]},
    }
)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    registry.reset()
    monkeypatch.setattr(settings, "honda_provider", "", raising=False)
    yield
    registry.reset()


def script(tmp_path, body: str) -> str:
    path = tmp_path / "bridge"
    path.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_silent_bridge_hits_a_bounded_timeout(tmp_path):
    path = script(
        tmp_path,
        """
        import sys, time
        for _ in sys.stdin:
            time.sleep(30)
        """,
    )
    provider = HondaExternalProvider(path, 1)
    started = time.monotonic()
    with pytest.raises(ProviderUnavailable):
        provider.handshake()
    elapsed = time.monotonic() - started
    assert elapsed < 8.0, f"the handshake waited {elapsed:.1f} s"
    assert provider.describe().state == "failed"


def test_half_written_reply_is_refused_without_hanging(tmp_path):
    path = script(
        tmp_path,
        """
        import sys, time
        sys.stdin.readline()
        sys.stdout.write('{"ok":true,"api":')
        sys.stdout.flush()
        time.sleep(30)
        """,
    )
    provider = HondaExternalProvider(path, 1)
    started = time.monotonic()
    with pytest.raises(ProviderUnavailable):
        provider.handshake()
    assert time.monotonic() - started < 8.0


def test_busy_adapter_falls_back_to_generic(tmp_path, monkeypatch):
    path = script(
        tmp_path,
        f"""
        import json, sys
        for line in sys.stdin:
            request = json.loads(line)
            if request.get("op") == "describe":
                print({DESCRIBE!r}, flush=True)
            else:
                print('{{"ok":true,"modules":[]}}', flush=True)
        """,
    )
    monkeypatch.setattr(settings, "honda_provider", path, raising=False)
    key = registry._adapter_key(7)
    leases.acquire(key, "another-process")
    try:
        provider = registry.provider_for(7)
        assert provider.describe().source == "generic-obd"
    finally:
        leases.release("another-process")


def test_generic_read_vin_without_a_session_says_why():
    provider = GenericOBDProvider(9999)
    with pytest.raises(ProviderUnavailable):
        provider.read(Request("read_vin"))


def test_closed_bridge_fails_cleanly_and_closes_twice(tmp_path):
    path = script(
        tmp_path,
        f"""
        import json, sys
        for line in sys.stdin:
            request = json.loads(line)
            if request.get("op") == "describe":
                print({DESCRIBE!r}, flush=True)
            elif request.get("op") == "scan":
                print('{{"ok":true,"modules":[{{"key":"pgmfi","name":"PGM-FI","state":"answered"}}]}}', flush=True)
        """,
    )
    provider = HondaExternalProvider(path, 1)
    provider.handshake()
    assert provider.scan(Request("scan"))[0]["key"] == "pgmfi"
    provider.close()
    with pytest.raises(ProviderUnavailable):
        provider.scan(Request("scan"))
    provider.close()


def test_scan_refuses_an_operation_that_changes_the_vehicle():
    from app.services.providers.contract import guard
    from app.services.providers import ReadOnlyViolation

    for op in ("clear_dtcs", "actuate_fan", "write_vtc", "security_access", "flash_ecu"):
        with pytest.raises(ReadOnlyViolation):
            Request(op)
        with pytest.raises(ReadOnlyViolation):
            guard(op)
