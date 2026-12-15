"""Windows bundle: PyInstaller spec, Inno Setup installer, build script, and a run test."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = ROOT / "packaging"
SPEC = PACKAGING / "TIM.spec"
ISS = PACKAGING / "TIM.iss"
BUILD = PACKAGING / "build_windows.ps1"
ENTRY = PACKAGING / "entry.py"
EXE = ROOT / "dist" / "TIM" / "T.I.M..exe"


def test_spec_bundles_the_window_and_the_app_folder():
    text = SPEC.read_text()
    assert "PySide6.QtWebEngineWidgets" in text
    assert "PySide6.QtWebEngineCore" in text
    assert '"app/static"' in text
    assert '"app/templates"' in text
    assert 'name="T.I.M."' in text
    assert 'name="TIM"' in text
    assert "collect_submodules(\"uvicorn\")" in text


def test_spec_keeps_the_app_folder_discoverable():
    text = SPEC.read_text()
    # app/config.py finds static/ and templates/ from app/../, so the app folder
    # must sit inside the bundle at the same depth as in the checkout.
    assert '("app/static")' in text or '"app/static"' in text
    assert "pathex=[str(CHECKOUT)]" in text


def test_installer_makes_the_shortcuts_with_the_bundled_exe():
    text = ISS.read_text()
    assert "#define AppExe \"T.I.M..exe\"" in text
    assert 'Name: "{autodesktop}\\{#AppName}"' in text
    assert 'Name: "{group}\\{#AppName}"' in text
    assert 'Filename: "{app}\\{#AppExe}"' in text
    assert 'Source: "..\\dist\\TIM\\*"' in text
    assert "{localappdata}\\Programs\\T.I.M." in text
    assert "UninstallDisplayIcon={app}\\{#AppExe}" in text
    assert "AppId=" in text


def test_build_script_installs_pyinstaller_and_zips_the_bundle():
    text = BUILD.read_text()
    assert "requirements-packaging.txt" in text
    assert "PyInstaller" in text
    assert "packaging\\TIM.spec" in text
    assert "Compress-Archive" in text
    assert "T.I.M.-bundle.zip" in text
    assert "ISCC" in text


def test_build_script_writes_the_installer_checksum():
    text = BUILD.read_text()
    assert "T.I.M.-Setup.exe.sha256" in text or "$Setup.sha256" in text
    assert "Get-FileHash -Algorithm SHA256" in text
    assert "T.I.M.-Setup.exe" in text
    assert text.index("& $Iscc") < text.index("Get-FileHash")


def test_packaging_requirements_name_pyinstaller():
    text = (ROOT / "requirements-packaging.txt").read_text().lower()
    assert "pyinstaller" in text


def test_entry_point_opens_the_desktop_window():
    text = ENTRY.read_text()
    assert "from app.desktop import main" in text
    assert "main(sys.argv[1:])" in text
    assert "webbrowser" not in text


@pytest.mark.skipif(sys.platform != "win32", reason="the bundle builds and runs on Windows only")
@pytest.mark.skipif(not EXE.is_file(), reason="no bundle built yet")
def test_built_bundle_opens_a_window_and_exits(tmp_path):
    shot = tmp_path / "bundle.png"
    done = subprocess.run(
        [str(EXE), "--screenshot", str(shot)],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert shot.is_file(), "the bundle did not draw a window"
    assert shot.stat().st_size > 20000, "the window was blank"
