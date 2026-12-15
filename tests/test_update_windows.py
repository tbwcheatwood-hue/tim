"""Windows updater: GitHub Release lookup, SHA256 verification, silent installer, clean refusals."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app import version

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "update_windows.ps1"
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
needs_powershell = pytest.mark.skipif(
    POWERSHELL is None or sys.platform != "win32",
    reason="needs Windows PowerShell",
)
HELLO_SHA256 = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
BAD_SHA256 = "0" * 64


def text() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def function_block(name: str) -> str:
    body = text()
    marker = f"function {name}("
    if marker not in body:
        marker = f"function {name} {{"
        start = body.index(marker) - 1
    else:
        start = body.index(marker)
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


def helpers(*names: str) -> str:
    return "\n".join(function_block(name) for name in names)


def run_ps(tmp_path: Path, body: str, timeout: int = 120) -> subprocess.CompletedProcess:
    script = tmp_path / "check.ps1"
    script.write_text(body, encoding="utf-8")
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def ps_object(payload: dict) -> str:
    # A single-quoted PowerShell here-string keeps the JSON exactly as written.
    return "$release = @'\n" + json.dumps(payload) + "\n'@ | ConvertFrom-Json\n"


def make_release(tag: str = "v9.9.9", body: str = "", files: dict[str, bytes] | None = None, extra_assets: list[dict] | None = None) -> tuple[dict, dict[str, bytes]]:
    files = dict(files or {})
    release = {"tag_name": tag, "body": body, "assets": []}
    for name in files:
        release["assets"].append({"name": name, "browser_download_url": f"http://127.0.0.1:{{port}}/{name}", "digest": ""})
    for asset in extra_assets or []:
        release["assets"].append(asset)
    return release, files


class FakeGitHub:
    """A local stand-in for the GitHub releases API and its asset downloads."""

    def __init__(self, release: dict, files: dict[str, bytes]):
        self.release = release
        self.files = files
        self.paths: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                path = urlsplit(self.path).path
                outer.paths.append(path)
                if path.startswith("/releases/latest") or "/releases/tags/" in path:
                    payload = json.dumps(outer.release).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                name = path.rsplit("/", 1)[-1]
                if name in outer.files:
                    data = outer.files[name]
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, *_args):
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        # Fill the {port} placeholders now that the port is known.
        for asset in self.release.get("assets", []):
            url = asset.get("browser_download_url", "")
            asset["browser_download_url"] = url.replace("{port}", str(self.port))
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.httpd.shutdown()
        self.httpd.server_close()


# ----- static checks -----


def test_script_uses_github_releases_and_a_checksum():
    body = text()
    assert "https://api.github.com/repos/tbwcheatwood-hue/tim" in body
    assert "/releases/latest" in body
    assert "/releases/tags/" in body
    assert "browser_download_url" in body
    assert "Get-FileHash -Algorithm SHA256" in body
    assert "Test-Sha256 $installerPath $expected" in body
    assert "The installer checksum does not match the release. The installer was not run." in body
    assert "no SHA256 checksum" in body
    assert body.index("$expected = Get-ExpectedSha256") < body.index("Save-ReleaseFile $installer.browser_download_url")
    assert body.index("if (-not (Test-Sha256 $installerPath $expected))") < body.index("$process = Start-Process -FilePath $installerPath")


def test_script_runs_the_installer_silently_and_can_restart():
    body = text()
    assert "/VERYSILENT" in body
    assert "/SUPPRESSMSGBOXES" in body
    assert "/NORESTART" in body
    assert "Start-Process -FilePath $installerPath" in body
    assert "tim-launch.ps1" in body
    assert "api/health" in body
    assert "Wait-TimHealth 45" in body
    assert 'Start-Process -FilePath $pythonw' in body


def test_script_has_the_plain_switches_and_check_only_plan():
    body = text()
    for switch in ("[switch]$CheckOnly", "[switch]$NoRestart", '[string]$Version = ""'):
        assert switch in body
    assert "Check only. Nothing will change." in body
    assert "No files were downloaded or changed." in body
    assert "-CheckOnly" in body and "-Version" in body and "-NoRestart" in body


def test_script_has_no_legacy_file_swapping_git_pull_or_backup_machinery():
    body = text()
    for gone in (
        "git pull",
        "git reset --hard",
        "PostMessage",
        "install_windows.ps1",
        "New-DataBackup",
        "Remove-OldBackups",
        "Invoke-Rollback",
        "-DiscardLocalChanges",
        "-NoBackup",
        "-KeepBackups",
        "data_dir.py",
        "update.log",
    ):
        assert gone not in body, f"the lean updater must not use {gone}"


def test_script_never_opens_a_browser_and_explains_refusals():
    body = text()
    for bad in ("xdg-open", "webbrowser"):
        assert bad not in body
    assert "GitHub could not be reached" in body
    assert "has no installer (Setup.exe) file" in body
    assert "was not found on GitHub" in body


# ----- PowerShell unit and integration checks -----


@needs_powershell
def test_script_parses():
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


@needs_powershell
def test_find_sha256_reads_checksum_files_and_release_notes(tmp_path):
    code = helpers("Find-Sha256ForFile") + f"""
$sums = "{HELLO_SHA256}  T.I.M.-Setup.exe`r`n{BAD_SHA256}  other.exe`r`n"
Write-Output ("sums=" + (Find-Sha256ForFile $sums "T.I.M.-Setup.exe"))
Write-Output ("other=" + (Find-Sha256ForFile $sums "other.exe"))
Write-Output ("missing=" + (Find-Sha256ForFile $sums "nothing.exe"))
Write-Output ("notes=" + (Find-Sha256ForFile "Build notes`nsha256: {HELLO_SHA256}`n" "T.I.M.-Setup.exe"))
Write-Output ("bare=" + (Find-Sha256ForFile "{HELLO_SHA256}" "T.I.M.-Setup.exe"))
Write-Output ("empty=" + (Find-Sha256ForFile "" "T.I.M.-Setup.exe"))
"""
    done = run_ps(tmp_path, code)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = dict(line.split("=", 1) for line in done.stdout.strip().splitlines())
    assert lines["sums"] == HELLO_SHA256
    assert lines["other"] == BAD_SHA256
    assert lines["missing"] == ""
    assert lines["notes"] == HELLO_SHA256
    assert lines["bare"] == HELLO_SHA256
    assert lines["empty"] == ""


@needs_powershell
def test_asset_selection_picks_the_setup_exe_and_its_checksum(tmp_path):
    release = {
        "tag_name": "v2.0.0",
        "body": "",
        "assets": [
            {"name": "T.I.M.-bundle.zip", "browser_download_url": "https://example.invalid/bundle.zip", "digest": ""},
            {"name": "T.I.M.-Setup.exe", "browser_download_url": "https://example.invalid/T.I.M.-Setup.exe", "digest": ""},
            {"name": "T.I.M.-Setup.exe.sha256", "browser_download_url": "https://example.invalid/T.I.M.-Setup.exe.sha256", "digest": ""},
        ],
    }
    code = helpers("Select-InstallerAsset", "Select-ChecksumAsset") + ps_object(release) + """
Write-Output ("installer=" + (Select-InstallerAsset $release).name)
Write-Output ("checksum=" + (Select-ChecksumAsset $release).name)
$bad = '{ "tag_name": "v2.0.0", "body": "", "assets": [{ "name": "T.I.M.-bundle.zip", "browser_download_url": "https://example.invalid/b.zip", "digest": "" }] }' | ConvertFrom-Json
$message = "no error"
try { $null = Select-InstallerAsset $bad } catch { $message = $_.Exception.Message }
Write-Output ("missing=" + $message)
"""
    done = run_ps(tmp_path, code)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = dict(line.split("=", 1) for line in done.stdout.strip().splitlines())
    assert lines["installer"] == "T.I.M.-Setup.exe"
    assert lines["checksum"] == "T.I.M.-Setup.exe.sha256"
    assert "has no installer" in lines["missing"]


@needs_powershell
def test_expected_checksum_comes_from_the_file_notes_or_asset_digest(tmp_path):
    base = {"tag_name": "v3.0.0", "body": "", "assets": [{"name": "T.I.M.-Setup.exe", "browser_download_url": "https://example.invalid/s.exe", "digest": ""}]}
    with_digest = json.loads(json.dumps(base))
    with_digest["assets"][0]["digest"] = f"sha256:{HELLO_SHA256}"
    with_notes = json.loads(json.dumps(base))
    with_notes["body"] = f"Changes`nsha256: {BAD_SHA256}`n"
    code = helpers("Select-InstallerAsset", "Find-Sha256ForFile", "Get-ExpectedSha256")
    code += ps_object(base)
    code += """
Write-Output ("file=" + (Get-ExpectedSha256 $release "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  T.I.M.-Setup.exe"))
$message = "no error"
try { $null = Get-ExpectedSha256 $release "" } catch { $message = $_.Exception.Message }
Write-Output ("none=" + $message)
"""
    code += ps_object(with_notes)
    code += 'Write-Output ("notes=" + (Get-ExpectedSha256 $release ""))\n'
    code += ps_object(with_digest)
    code += 'Write-Output ("digest=" + (Get-ExpectedSha256 $release ""))\n'
    done = run_ps(tmp_path, code)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = dict(line.split("=", 1) for line in done.stdout.strip().splitlines())
    assert lines["file"] == "a" * 64
    assert lines["notes"] == BAD_SHA256
    assert lines["digest"] == HELLO_SHA256
    assert "has no SHA256 checksum" in lines["none"]


@needs_powershell
def test_hash_verification_accepts_only_the_matching_file(tmp_path):
    sample = tmp_path / "sample.bin"
    sample.write_bytes(b"hello")
    code = helpers("Test-Sha256") + f"""
Write-Output ("good=" + (Test-Sha256 '{sample}' '{HELLO_SHA256}'))
Write-Output ("upper=" + (Test-Sha256 '{sample}' '{HELLO_SHA256.upper()}'))
Write-Output ("bad=" + (Test-Sha256 '{sample}' '{BAD_SHA256}'))
Write-Output ("missing=" + (Test-Sha256 '{tmp_path / "absent.bin"}' '{HELLO_SHA256}'))
Write-Output ("empty=" + (Test-Sha256 '{sample}' ''))
"""
    done = run_ps(tmp_path, code)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = dict(line.split("=", 1) for line in done.stdout.strip().splitlines())
    assert lines["good"] == "True"
    assert lines["upper"] == "True"
    assert lines["bad"] == "False"
    assert lines["missing"] == "False"
    assert lines["empty"] == "False"


@needs_powershell
def test_installer_arguments_are_silent_and_local_version_is_read(tmp_path):
    version_file = tmp_path / "version.py"
    version_file.write_text('BASE_VERSION = "2.3.4"\n', encoding="utf-8")
    code = helpers("Get-InstallerArguments", "Get-LocalVersion") + f"""
Write-Output ("args=" + (Get-InstallerArguments))
Write-Output ("version=" + (Get-LocalVersion '{version_file}'))
"""
    done = run_ps(tmp_path, code)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = dict(line.split("=", 1) for line in done.stdout.strip().splitlines())
    assert "/VERYSILENT" in lines["args"]
    assert "/SUPPRESSMSGBOXES" in lines["args"]
    assert "/NORESTART" in lines["args"]
    assert lines["version"] == "2.3.4"


@needs_powershell
def test_check_only_works_offline_and_changes_nothing():
    commands = [
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT), "-CheckOnly", "-ApiBase", "http://127.0.0.1:9"],
        [
            POWERSHELL,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(SCRIPT),
            "-CheckOnly",
            "-NoRestart",
            "-ApiBase",
            "http://127.0.0.1:9",
        ],
    ]
    for command in commands:
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stdout + done.stderr
        assert "Check only. Nothing will change." in done.stdout
        assert f"T.I.M. version: {version.BASE_VERSION}" in done.stdout
        assert "No files were downloaded or changed." in done.stdout
        assert "Running the installer" not in done.stdout
    assert "skipped (-NoRestart)" in done.stdout
    assert "After install: skipped" in done.stdout


@needs_powershell
def test_check_only_reports_the_release_and_its_checksum_source(tmp_path):
    files = {"T.I.M.-Setup.exe": b"installer", "T.I.M.-Setup.exe.sha256": f"{HELLO_SHA256}  T.I.M.-Setup.exe\n".encode()}
    release, files = make_release(tag="v9.9.9", files=files)
    with FakeGitHub(release, files) as server:
        done = subprocess.run(
            [
                POWERSHELL,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(SCRIPT),
                "-CheckOnly",
                "-NoRestart",
                "-ApiBase",
                f"http://127.0.0.1:{server.port}",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        assert "Release: v9.9.9" in done.stdout
        assert "Installer: T.I.M.-Setup.exe" in done.stdout
        assert "Checksum source: T.I.M.-Setup.exe.sha256" in done.stdout
        assert [path for path in server.paths if path != "/releases/latest"] == [], "check-only downloads nothing"


@needs_powershell
def test_a_bad_checksum_stops_before_the_installer_runs(tmp_path):
    files = {"T.I.M.-Setup.exe": b"not a real installer", "T.I.M.-Setup.exe.sha256": f"{BAD_SHA256}  T.I.M.-Setup.exe\n".encode()}
    release, files = make_release(tag="v9.9.9", files=files)
    with FakeGitHub(release, files) as server:
        done = subprocess.run(
            [
                POWERSHELL,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(SCRIPT),
                "-NoRestart",
                "-ApiBase",
                f"http://127.0.0.1:{server.port}",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        output = done.stdout + done.stderr
        assert done.returncode == 1, output
        assert "The installer checksum does not match the release. The installer was not run." in output
        assert "Running the installer silently" not in output
        assert "/T.I.M.-Setup.exe" in server.paths
        assert "/T.I.M.-Setup.exe.sha256" in server.paths


@needs_powershell
def test_a_release_with_no_checksum_is_refused_before_downloading():
    files = {"T.I.M.-Setup.exe": b"not a real installer"}
    release, files = make_release(tag="v9.9.9", files=files)
    with FakeGitHub(release, files) as server:
        done = subprocess.run(
            [
                POWERSHELL,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(SCRIPT),
                "-NoRestart",
                "-ApiBase",
                f"http://127.0.0.1:{server.port}",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        output = done.stdout + done.stderr
        assert done.returncode == 1, output
        assert "has no SHA256 checksum" in output
        assert "Running the installer silently" not in output
        assert [path for path in server.paths if path != "/releases/latest"] == []


@needs_powershell
def test_an_installed_version_that_is_current_stops_without_downloading():
    files = {"T.I.M.-Setup.exe": b"not a real installer", "T.I.M.-Setup.exe.sha256": f"{HELLO_SHA256}  T.I.M.-Setup.exe\n".encode()}
    release, files = make_release(tag=f"v{version.BASE_VERSION}", files=files)
    with FakeGitHub(release, files) as server:
        done = subprocess.run(
            [
                POWERSHELL,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(SCRIPT),
                "-NoRestart",
                "-ApiBase",
                f"http://127.0.0.1:{server.port}",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        output = done.stdout + done.stderr
        assert done.returncode == 0, output
        assert "is already the latest release" in output
        assert "Running the installer silently" not in output
        assert [path for path in server.paths if path != "/releases/latest"] == []
