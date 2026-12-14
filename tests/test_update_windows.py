"""Windows update script: close the app, pull, reinstall, and change nothing on -CheckOnly."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "update_windows.ps1"
INSTALL_CALL = "& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Install"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
needs_powershell = pytest.mark.skipif(
    POWERSHELL is None or sys.platform != "win32",
    reason="needs Windows PowerShell and a Windows checkout",
)


def test_script_pulls_then_reinstalls():
    text = SCRIPT.read_text()
    assert "git pull --ff-only" in text
    assert "install_windows.ps1" in text
    assert INSTALL_CALL in text
    assert "-CheckOnly" in text
    assert "-DiscardLocalChanges" in text
    assert text.index("git pull --ff-only") < text.index(INSTALL_CALL)


def test_script_closes_the_window_before_it_installs():
    text = SCRIPT.read_text()
    assert "app.desktop" in text
    assert "Stop-Process" in text
    assert text.index("Stop-Process") < text.index(INSTALL_CALL)


def test_script_keeps_the_shortcut_target_and_opens_no_browser():
    text = SCRIPT.read_text()
    install = (ROOT / "scripts" / "install_windows.ps1").read_text()
    assert "pythonw.exe" in install
    assert "-m app.desktop" in install
    for bad in ("xdg-open", "webbrowser", "Start-Process", "http://127.0.0.1"):
        assert bad not in text


def test_script_stops_when_a_tracked_file_was_edited():
    text = SCRIPT.read_text()
    assert "Update stopped" in text
    assert "Checkout:" in text
    assert "git status --porcelain" in text
    assert text.index("Update stopped") < text.index("Stop-Process")


def test_untracked_files_do_not_stop_the_update():
    text = SCRIPT.read_text()
    assert "^\\?\\?" in text
    assert "untracked file(s) are left alone" in text


@needs_powershell
def test_check_only_reports_the_plan_and_changes_nothing():
    def head() -> str:
        return subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    before = head()
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-CheckOnly"],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Check only. Nothing will change." in result.stdout
    assert "T.I.M. is at commit " in result.stdout
    assert "git pull --ff-only" in result.stdout
    assert "Installing the Windows app" not in result.stdout
    assert head() == before
