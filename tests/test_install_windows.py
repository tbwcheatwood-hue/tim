"""Windows install: pinned packages, Python check, and a shortcut icon outside the checkout."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "install_windows.ps1"
MAKE_ICON = ROOT / "scripts" / "make_icon.py"
LOCK = ROOT / "requirements-lock.txt"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
needs_powershell = pytest.mark.skipif(
    POWERSHELL is None or sys.platform != "win32",
    reason="needs Windows PowerShell and a Windows checkout",
)


def test_install_never_writes_the_tracked_icons():
    text = SCRIPT.read_text()
    assert "app\\static\\icons" not in text
    assert "app/static/icons" not in text
    assert "--ico" in text
    assert "tim.ico" in text


def test_install_uses_the_lock_file_and_sets_up_the_data_folder():
    text = SCRIPT.read_text()
    assert "requirements-lock.txt" in text
    assert "prepare_data.py" in text
    assert text.index("requirements-lock.txt") < text.index("prepare_data.py")
    assert text.index("prepare_data.py") < text.index("--ico")


def test_install_checks_the_python_version():
    text = SCRIPT.read_text()
    assert "(3, 10)" in text
    assert "Python 3.10 or newer" in text


def test_install_keeps_the_shortcut_target():
    text = SCRIPT.read_text()
    assert "pythonw.exe" in text
    assert "-m app.desktop" in text
    assert "T.I.M.lnk" in text
    assert 'GetFolderPath("Programs")' in text
    assert "http://" not in text


def test_lock_file_pins_every_package():
    assert LOCK.is_file()
    lines = [line.strip() for line in LOCK.read_text().splitlines()]
    lines = [line for line in lines if line and not line.startswith("#")]
    assert lines
    assert all("==" in line for line in lines), [line for line in lines if "==" not in line]
    names = {line.split("==")[0].lower().replace("_", "-") for line in lines}
    for needed in ("fastapi", "uvicorn", "pytest", "pyside6", "pillow"):
        assert needed in names


def test_icon_writer_leaves_the_tracked_icons_alone(tmp_path):
    target = tmp_path / "nested" / "tim.ico"
    done = subprocess.run(
        [sys.executable, str(MAKE_ICON), "--ico", str(target)],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert target.is_file()
    assert target.stat().st_size > 1000
    status = subprocess.run(
        ["git", "-C", str(ROOT), "status", "--porcelain", "--", "app/static/icons"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert status.stdout.strip() == "", "the install must not dirty the tracked icons"


def test_icon_writer_still_draws_the_page_icons_by_default():
    text = MAKE_ICON.read_text()
    assert "icon-512.png" in text
    assert "icon-192.png" in text
    assert "args.ico is None" in text


@needs_powershell
def test_install_script_parses():
    command = (
        "$tokens = $null; $errors = $null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{SCRIPT}', [ref]$tokens, [ref]$errors) > $null; "
        "if ($errors) { $errors | ForEach-Object { $_.Message }; exit 1 }"
    )
    done = subprocess.run(
        [POWERSHELL, "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
