"""Windows layout: data outside the checkout, a one-time copy, and one version string."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app import config, version


def make_settings(monkeypatch, root: Path) -> config.Settings:
    monkeypatch.delenv("TIM_DATA_DIR", raising=False)
    monkeypatch.setattr(config.Settings, "__init__", config.Settings.__init__)
    built = config.Settings()
    built.root = root
    built.data_dir = root.parent / "outside" / "data"
    built.db_path = built.data_dir / "tim.db"
    return built


def test_windows_data_folder_is_not_inside_the_checkout(monkeypatch, tmp_path):
    monkeypatch.setattr(config.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    assert config.default_data_dir(tmp_path / "tim") == tmp_path / "AppData" / "Local" / "TIM" / "data"


def test_other_systems_keep_data_in_the_checkout(monkeypatch, tmp_path):
    monkeypatch.setattr(config.sys, "platform", "linux")
    assert config.default_data_dir(tmp_path / "tim") == tmp_path / "tim" / "data"


def test_old_checkout_data_is_copied_once(monkeypatch, tmp_path):
    root = tmp_path / "tim"
    (root / "data" / "uploads").mkdir(parents=True)
    (root / "data" / "tim.db").write_bytes(b"sqlite")
    (root / "data" / "uploads" / "manual.pdf").write_bytes(b"pdf")
    (root / "data" / "desktop-cache").mkdir()
    (root / "data" / "desktop-cache" / "cache.bin").write_bytes(b"cache")
    settings = make_settings(monkeypatch, root)

    assert settings.migrate_checkout_data() == settings.data_dir
    assert (settings.data_dir / "tim.db").read_bytes() == b"sqlite"
    assert (settings.data_dir / "uploads" / "manual.pdf").exists()
    assert not (settings.data_dir / "desktop-cache").exists()
    assert (settings.data_dir / config.DATA_MARKER).exists()
    assert (root / "data" / "tim.db").exists(), "the old folder is left as it was"

    assert settings.migrate_checkout_data() is None, "the copy runs only once"


def test_data_folder_choice_is_not_copied_when_given(monkeypatch, tmp_path):
    root = tmp_path / "tim"
    (root / "data").mkdir(parents=True)
    (root / "data" / "tim.db").write_bytes(b"sqlite")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TIM_DATA_DIR", str(tmp_path / "chosen"))
    built = config.Settings()
    built.root = root
    built.data_dir = tmp_path / "chosen"
    assert built.migrate_checkout_data() is None
    assert not (tmp_path / "chosen").exists()


def test_empty_checkout_data_is_ignored(monkeypatch, tmp_path):
    root = tmp_path / "tim"
    (root / "data").mkdir(parents=True)
    settings = make_settings(monkeypatch, root)
    assert settings.migrate_checkout_data() is None
    assert not (settings.data_dir / config.DATA_MARKER).exists()


def test_data_folder_outside_the_checkout_is_reported(monkeypatch, tmp_path):
    settings = make_settings(monkeypatch, tmp_path / "tim")
    assert settings.data_dir_is_outside_checkout()
    settings.data_dir = tmp_path / "tim" / "data"
    assert not settings.data_dir_is_outside_checkout()


def test_version_shows_the_commit_when_git_is_there():
    text = version.version_string()
    assert text.startswith(version.BASE_VERSION)
    if (version.ROOT / ".git").exists():
        assert text.startswith(f"{version.BASE_VERSION} (")


def test_version_without_git_is_just_the_number(monkeypatch, tmp_path):
    monkeypatch.setattr(version, "ROOT", tmp_path)
    assert version.version_string() == version.BASE_VERSION
    assert version.is_checkout() is False


def test_update_check_is_plain_when_there_is_no_git(monkeypatch, tmp_path):
    monkeypatch.setattr(version, "ROOT", tmp_path)
    result = version.check_for_updates(fetch=True)
    assert result == {"ok": False, "behind": 0, "message": version.NO_CHECKOUT, "commit": None}


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows data rule only")
def test_installed_windows_copy_keeps_data_outside(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.delenv("TIM_DATA_DIR", raising=False)
    fresh = config.Settings()
    assert fresh.data_dir == tmp_path / "Local" / "TIM" / "data"
    assert fresh.data_dir_is_outside_checkout()
