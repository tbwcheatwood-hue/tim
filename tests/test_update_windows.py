"""Windows update script: back up, close, pull, reinstall, restart, log, roll back."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "update_windows.ps1"
INSTALL_CALL = "& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $Install"
PULL_CALL = "$Pull = & git pull --ff-only 2>&1"
RESTART_CALL = "$started = Start-TimApp -RootPath $Root -Seconds 45"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
needs_powershell = pytest.mark.skipif(
    POWERSHELL is None or sys.platform != "win32",
    reason="needs Windows PowerShell and a Windows checkout",
)


def text() -> str:
    return SCRIPT.read_text()


def test_script_pulls_then_reinstalls():
    body = text()
    assert PULL_CALL in body
    assert "install_windows.ps1" in body
    assert INSTALL_CALL in body
    assert "-CheckOnly" in body
    assert "-DiscardLocalChanges" in body
    assert body.index(PULL_CALL) < body.index(INSTALL_CALL)


def test_script_backs_up_the_data_folder_before_it_pulls():
    body = text()
    assert '"data_dir.py"' in body
    assert "New-DataBackup -DataPath $DataDir" in body
    assert "yyyyMMdd-HHmmss" in body
    assert '"update-" + $stamp' in body
    assert "TIM\\backups" in body, "backups live outside the data folder"
    assert '"TIM\\data"' in body, "the data folder is found without the virtualenv too"
    assert "$env:TIM_DATA_DIR" in body, "a chosen data folder is used"
    for item in ("tim.db", "uploads", "audio", "models3d", "seed"):
        assert f'"{item}"' in body
    assert body.index("New-DataBackup -DataPath $DataDir") < body.index(PULL_CALL)


def test_script_closes_the_window_with_a_close_message_before_installing():
    body = text()
    assert "app.desktop" in body
    assert "PostMessage" in body
    assert "0x0010" in body
    assert "MainWindowHandle" in body
    assert "Stop-Process" in body, "a stopped process is the fallback"
    assert body.index("PostMessage") < body.index("Stop-Process")
    assert body.index("Close-TimWindows -Processes") < body.index(INSTALL_CALL)
    assert "Wait-PortFree 8844" in body


def test_nothing_is_closed_when_the_update_refuses_to_run():
    body = text()
    assert body.index("Update stopped. Commit or undo those changes") < body.index("Close-TimWindows -Processes")


def test_script_restarts_tim_and_waits_for_health():
    body = text()
    assert "tim-launch.ps1" in body
    assert "api/health" in body
    assert "Wait-TimHealth" in body
    assert RESTART_CALL in body
    assert body.index(INSTALL_CALL) < body.index(RESTART_CALL)
    assert '"http://127.0.0.1:8844/api/health"' in body


def test_script_has_the_new_switches():
    body = text()
    for switch in ("[switch]$NoRestart", "[switch]$NoBackup", "[string]$Version", "[int]$KeepBackups = 3"):
        assert switch in body


def test_close_skips_the_launcher_that_has_no_window():
    body = text()
    skip = "if ($proc.MainWindowHandle -eq [IntPtr]::Zero) { continue }"
    assert skip in body, "a process without a window is not sent a close message"
    assert body.index(skip) < body.index("PostMessage($proc.MainWindowHandle")
    assert "They close by themselves after the window closes." in body
    assert "stayed open, so they were stopped" in body, "stopping is the last resort"


def test_old_backups_are_kept_to_a_limit():
    body = text()
    assert "function Remove-OldBackups" in body
    assert 'Where-Object { $_.Name -like "update-*" }' in body
    assert body.index("New-DataBackup -DataPath $DataDir") < body.index("Remove-OldBackups -Root")
    assert "$KeepPath -and $folder.FullName -eq $KeepPath" in body, "the new backup stays"
    assert "$Keep -lt 1" in body, "at least one backup stays"


def function_block(name: str) -> str:
    body = text()
    start = body.index(f"function {name}(")
    depth = 0
    for index in range(body.index("{", start), len(body)):
        char = body[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return body[start : index + 1]
    raise AssertionError(f"function {name} has no closing brace")


@needs_powershell
def test_trimming_keeps_only_the_newest_backups(tmp_path):
    backup_root = tmp_path / "backups"
    backup_root.mkdir()
    names = [f"update-2026121{index}-000000" for index in range(1, 6)]
    for name in names:
        (backup_root / name).mkdir()
        (backup_root / name / "tim.db").write_text("x")
    (backup_root / "not-a-backup").mkdir()

    keep = backup_root / names[-1]
    script = tmp_path / "trim.ps1"
    script.write_text(
        function_block("Remove-OldBackups")
        + f"\n$result = Remove-OldBackups -Root '{backup_root}' -KeepPath '{keep}' -Keep 3\n"
        + "Write-Output ('removed=' + ($result.Removed -join ','))\n"
    )
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(item.name for item in backup_root.iterdir()) == sorted(names[-3:] + ["not-a-backup"])
    removed = result.stdout.strip().split("=", 1)[-1].split(",")
    assert sorted(removed) == sorted(names[:2])


def test_script_writes_an_update_log():
    body = text()
    assert "update.log" in body
    assert "Add-Content" in body
    assert "result={1}" in body
    for result in ("finished", "install failed", "start check failed"):
        assert result in body


def test_script_rolls_back_on_a_failed_install_or_start():
    body = text()
    assert "git reset --hard $OldCommit" in body
    assert "Restore-DataBackup -BackupPath $BackupPath" in body
    assert "rolled back" in body
    assert 'Invoke-Rollback -Result "install failed"' in body
    assert 'Invoke-Rollback -Result "start check failed"' in body


def test_script_explains_a_diverged_copy_in_plain_words():
    body = text()
    assert "commit(s) that are not on GitHub" in body
    assert "git reset --hard origin/main" in body
    assert "untracked working tree files would be overwritten" in body
    assert "is on a tag, not on a branch" in body


def test_script_does_not_open_a_browser():
    body = text()
    for bad in ("xdg-open", "webbrowser"):
        assert bad not in body
    assert body.count("http://") == 1, "the only address is the local health check"
    assert "Start-Process -FilePath $pythonw" in body


def test_script_stops_when_a_tracked_file_was_edited():
    body = text()
    assert "Update stopped" in body
    assert "Checkout:" in body
    assert "git status --porcelain" in body


def test_untracked_files_do_not_stop_the_update():
    body = text()
    assert "^\\?\\?" in body
    assert "untracked file(s) are left alone" in body


def test_redrawn_icons_are_restored_before_the_pull():
    body = text()
    assert "git checkout -- app/static/icons" in body
    assert body.index("git checkout -- app/static/icons") < body.index(PULL_CALL)


@needs_powershell
def test_check_only_reports_the_plan_and_changes_nothing(monkeypatch):
    def head() -> str:
        return subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    monkeypatch.setenv("LOCALAPPDATA", os.environ.get("LOCALAPPDATA", ""))
    backup_root = Path(os.environ["LOCALAPPDATA"]) / "TIM" / "backups"
    backups_before = sorted(backup_root.iterdir()) if backup_root.is_dir() else None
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
    assert "Data folder: " in result.stdout
    assert "Back up: " in result.stdout
    assert "After the install: " in result.stdout
    assert "git pull --ff-only" in result.stdout
    assert "Installing the Windows app" not in result.stdout

    log_line = [line for line in result.stdout.splitlines() if line.startswith("Log: ")]
    assert log_line, "the plan names the update log"
    log_path = Path(log_line[0][5:].strip())
    assert not log_path.exists(), "-CheckOnly must not write the log"

    if backups_before is None:
        assert not backup_root.is_dir(), "-CheckOnly must not create backups"
    else:
        assert sorted(backup_root.iterdir()) == backups_before
    assert head() == before


@needs_powershell
def test_check_only_honours_no_backup_and_no_restart():
    result = subprocess.run(
        [
            POWERSHELL,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(SCRIPT),
            "-CheckOnly",
            "-NoBackup",
            "-NoRestart",
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Back up: skipped (-NoBackup)." in result.stdout
    assert "skipped (-NoRestart)" in result.stdout
    assert re.search(r"Check only", result.stdout)
