"""Desktop window: local-only navigation, one running instance, no browser launcher."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

from app.desktop import InstanceBridge, is_app_url, pick_port

ROOT = Path(__file__).resolve().parents[1]


def test_navigation_stays_on_the_local_app():
    assert is_app_url("http://127.0.0.1:8844/", 8844)
    assert is_app_url("http://127.0.0.1:8844/devices/1?hud=1", 8844)
    assert is_app_url("http://localhost:8844/settings", 8844)
    assert is_app_url("about:blank", 8844)
    assert not is_app_url("https://example.com/", 8844)
    assert not is_app_url("http://127.0.0.1:80/", 8844)
    assert not is_app_url("file:///etc/passwd", 8844)


def test_free_port_is_owned_by_this_process():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    chosen, owns = pick_port(port)
    assert (chosen, owns) == (port, True)


def test_existing_tim_is_reused(monkeypatch):
    monkeypatch.setattr("app.desktop.health_is_tim", lambda port: port == 8844)
    chosen, owns = pick_port(8844)
    assert (chosen, owns) == (8844, False)


def test_foreign_listener_is_skipped(monkeypatch):
    monkeypatch.setattr("app.desktop.health_is_tim", lambda _port: False)
    monkeypatch.setattr("app.desktop.port_in_use", lambda port: port == 8844)
    monkeypatch.setattr("app.desktop.free_port", lambda: 32123)
    chosen, owns = pick_port(8844)
    assert (chosen, owns) == (32123, True)


def test_second_launch_raises_the_running_window(tmp_path):
    first = InstanceBridge(tmp_path)
    assert first.claim()
    raised = threading.Event()

    def serve():
        deadline = time.time() + 2
        while time.time() < deadline:
            if first.poll():
                raised.set()
                return
            time.sleep(0.02)

    thread = threading.Thread(target=serve)
    thread.start()
    second = InstanceBridge(tmp_path)
    try:
        assert second.claim() is False
        thread.join(timeout=2)
        assert raised.is_set()
    finally:
        first.close()
        assert not (tmp_path / "desktop.json").exists()


def test_linux_launcher_opens_the_desktop_window():
    text = (ROOT / "scripts" / "tim-launch").read_text()
    assert "app.desktop" in text
    assert "xdg-open" not in text
    assert "webbrowser" not in text


def test_windows_install_creates_shortcuts_without_a_browser():
    text = (ROOT / "scripts" / "install_windows.ps1").read_text()
    assert "pythonw.exe" in text
    assert "-m app.desktop" in text
    assert "T.I.M.lnk" in text
    assert 'GetFolderPath("Programs")' in text
    assert "Start-Process" not in text or "http" not in text
    assert "xdg-open" not in text
    launch = (ROOT / "scripts" / "tim-launch.ps1").read_text()
    assert "pythonw.exe" in launch
    assert "app.desktop" in launch
    assert "Start-Process" in launch
    assert "http://" not in launch
