"""Version string and update check for Telemetry and Interface Module (T.I.M.)."""

from __future__ import annotations

import subprocess
from pathlib import Path

BASE_VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parents[1]

UP_TO_DATE = "T.I.M. is up to date."
NEW_COMMITS = "{count} new commit(s) on GitHub. Close T.I.M. and run scripts\\update_windows.ps1 in the checkout."
NO_CHECKOUT = "This copy has no git history, so it cannot check GitHub for updates."
NO_NETWORK = "GitHub could not be reached. Check the connection, then try again."


def _git(*args: str, timeout: float = 5.0) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(ROOT), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip()


def commit() -> str | None:
    return _git("rev-parse", "--short", "HEAD") or None


def branch() -> str | None:
    return _git("rev-parse", "--abbrev-ref", "HEAD") or None


def version_string() -> str:
    """The app version, with the commit when this copy has git history."""
    found = commit()
    return f"{BASE_VERSION} ({found})" if found else BASE_VERSION


def is_checkout() -> bool:
    return (ROOT / ".git").exists() and commit() is not None


def check_for_updates(fetch: bool = True, timeout: float = 8.0) -> dict:
    """Ask GitHub for new commits. Never raises, so the window can always show the result."""
    if not is_checkout():
        return {"ok": False, "behind": 0, "message": NO_CHECKOUT, "commit": None}
    if fetch and _git("fetch", "--quiet", "origin", timeout=timeout) is None:
        return {"ok": False, "behind": 0, "message": NO_NETWORK, "commit": commit()}
    behind_text = _git("rev-list", "--count", "HEAD..@{upstream}") or _git("rev-list", "--count", "HEAD..origin/main")
    if behind_text is None:
        return {"ok": False, "behind": 0, "message": NO_NETWORK, "commit": commit()}
    try:
        behind = int(behind_text)
    except ValueError:
        behind = 0
    message = UP_TO_DATE if behind == 0 else NEW_COMMITS.format(count=behind)
    return {"ok": True, "behind": behind, "message": message, "commit": commit()}
