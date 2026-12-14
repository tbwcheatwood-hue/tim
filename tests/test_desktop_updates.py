"""The in-window update check: plain text, Help menu items, and no Qt needed for the text."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from app import version
from app.desktop import update_text

ROOT = Path(__file__).resolve().parents[1]


def test_up_to_date_text_says_so():
    text = update_text({"ok": True, "behind": 0, "message": version.UP_TO_DATE, "commit": "abc123"})
    assert version.UP_TO_DATE in text
    assert "already the newest version" in text
    assert version.version_string().split(" (")[0] in text


def test_new_commits_text_counts_them():
    text = update_text(
        {"ok": True, "behind": 3, "message": version.NEW_COMMITS.format(count=3), "commit": None}
    )
    assert "3 new commit(s)" in text
    assert "scripts\\update_windows.ps1" in text
    assert "already the newest version" not in text


def test_failure_text_is_plain_and_shows_no_newest_line():
    text = update_text({"ok": False, "behind": 0, "message": version.NO_NETWORK, "commit": None})
    assert version.NO_NETWORK in text
    assert "already the newest version" not in text


def test_window_has_the_help_items_and_checks_in_the_background():
    text = (ROOT / "app" / "desktop.py").read_text()
    assert 'addMenu("Help")' in text
    assert "About T.I.M." in text
    assert "Check for updates" in text
    assert 'QKeySequence("Ctrl+U")' in text
    assert "version.check_for_updates()" in text
    assert "threading.Thread(" in text
    assert "QTimer.singleShot(0, window" in text
    assert "GLib.idle_add(show_update_result" in text


def test_desktop_module_imports_without_qt():
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import app.desktop; assert 'PySide6' not in sys.modules; print('no qt')",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert "no qt" in done.stdout
