"""Windows launch check: the real window starts, draws the page, exits, and frees port 8844.

This is the check GitHub Actions runs. It takes a few seconds and needs a desktop
session, so it runs on Windows only.
"""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PORT = 8844
# A window that drew the page writes about 44 KB. A blank window writes about 6 KB.
MIN_SCREENSHOT_BYTES = 20000

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="starts the Windows desktop window")


def port_is_free() -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", PORT)) != 0


def test_window_starts_draws_and_leaves_the_port_free(tmp_path):
    pytest.importorskip("PySide6")
    shot = tmp_path / "shot.png"
    assert port_is_free(), f"something already answers on {PORT}"

    try:
        result = subprocess.run(
            [sys.executable, "-m", "app.desktop", "--screenshot", str(shot)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("the window did not close by itself within 120 s")

    assert result.returncode == 0, result.stdout + result.stderr
    assert shot.is_file(), "the window wrote no screenshot"
    assert shot.stat().st_size > MIN_SCREENSHOT_BYTES, "the window did not draw the page"
    assert port_is_free(), f"the app left a listener on {PORT}"
