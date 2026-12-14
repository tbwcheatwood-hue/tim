"""Desktop window for Telemetry and Interface Module (T.I.M.).

Linux opens a GTK window (WebKitGTK). Windows, and Linux when PySide6 is
installed, open a Qt window. Neither path launches a browser. The shop-floor
screens run inside that window, and Library, Settings, and Save use the
native menu bar and file dialogs.
"""

from __future__ import annotations

import argparse
import json
import logging
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from app import version
from app.config import settings

PREFERRED_PORT = 8844
APP_SHORT = "T.I.M."
BOOT_SCRIPT = """
document.documentElement.classList.add("tim-desktop");
if (navigator.serviceWorker) {
  navigator.serviceWorker.register = function () {
    return Promise.reject(new Error("desktop"));
  };
}
"""


def update_text(result: dict, current: str | None = None) -> str:
    """Plain text for the update dialog. Kept free of Qt so it is easy to test."""
    current = current or version.version_string()
    message = result.get("message") or "GitHub gave no answer."
    lines = [f"T.I.M. {current}", "", message]
    if result.get("ok") and not result.get("behind"):
        lines.append("This window is already the newest version.")
    return "\n".join(lines)


def is_app_url(url: str, port: int) -> bool:
    """Allow only this app's local pages, plus the schemes a page uses internally."""
    from urllib.parse import urlparse

    parsed = urlparse(url or "")
    if parsed.scheme in {"about", "blob", "data"}:
        return True
    if parsed.scheme != "http":
        return False
    host = (parsed.hostname or "").lower()
    if host not in {"127.0.0.1", "localhost"}:
        return False
    return parsed.port in {None, port}


def health_is_tim(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=0.4) as response:
            if response.status != 200:
                return False
            body = json.loads(response.read().decode())
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError, ValueError):
        return False
    return body.get("short") == APP_SHORT


def port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def pick_port(preferred: int = PREFERRED_PORT) -> tuple[int, bool]:
    """Return (port, owns_server). An existing T.I.M. is reused and not shut down."""
    if health_is_tim(preferred):
        return preferred, False
    if not port_in_use(preferred):
        return preferred, True
    return free_port(), True


class InstanceBridge:
    """Second launch asks the running window to come forward, then exits."""

    def __init__(self, directory: Path):
        self.path = directory / "desktop.json"
        self.sock: socket.socket | None = None
        self._port = 0

    def claim(self) -> bool:
        if self.path.exists():
            try:
                info = json.loads(self.path.read_text())
                if _ping(int(info.get("port", 0))):
                    return False
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                pass
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.sock.setblocking(False)
        self._port = self.sock.getsockname()[1]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"port": self._port, "pid": _pid()}))
        return True

    def poll(self) -> bool:
        if self.sock is None:
            return False
        try:
            conn, _addr = self.sock.accept()
        except BlockingIOError:
            return False
        with conn:
            conn.settimeout(0.5)
            try:
                data = conn.recv(16)
                if data.startswith(b"raise"):
                    conn.sendall(b"ok")
                    return True
            except OSError:
                return False
        return False

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None
        try:
            info = json.loads(self.path.read_text())
            if int(info.get("pid", -1)) == _pid():
                self.path.unlink(missing_ok=True)
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass


def _ping(port: int) -> bool:
    if port <= 0:
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), 0.4) as conn:
            conn.sendall(b"raise")
            return conn.recv(8).startswith(b"ok")
    except OSError:
        return False


def _pid() -> int:
    import os

    return os.getpid()


class LocalServer:
    def __init__(self, port: int, owned: bool):
        self.port = port
        self.owned = owned
        self.server = None
        self.thread: threading.Thread | None = None

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        if not self.owned:
            return
        import uvicorn

        from app.main import app as fastapi_app

        log_path = settings.data_dir / "tim.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        config = uvicorn.Config(
            fastapi_app,
            host="127.0.0.1",
            port=self.port,
            log_level="info",
            access_log=False,
            log_config=_file_log(log_path),
        )
        self.server = uvicorn.Server(config)
        self.server.install_signal_handlers = lambda: None
        self.thread = threading.Thread(target=self.server.run, name="tim-http", daemon=True)
        self.thread.start()
        self._wait_until_ready()

    def stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
            if self.thread is not None:
                self.thread.join(timeout=3)

    def _wait_until_ready(self) -> None:
        deadline = time.time() + 20
        while time.time() < deadline:
            if health_is_tim(self.port):
                return
            if self.thread is not None and not self.thread.is_alive():
                raise RuntimeError(f"T.I.M. stopped during startup. See {settings.data_dir / 'tim.log'}")
            time.sleep(0.05)
        raise RuntimeError(f"T.I.M. did not answer on {self.origin}. See {settings.data_dir / 'tim.log'}")


def _file_log(path: Path) -> dict:
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"default": {"format": "%(asctime)s %(levelname)s %(message)s"}},
        "handlers": {
            "file": {
                "class": "logging.FileHandler",
                "filename": str(path),
                "formatter": "default",
            }
        },
        "loggers": {
            "uvicorn": {"handlers": ["file"], "level": "INFO"},
            "uvicorn.error": {"handlers": ["file"], "level": "INFO"},
        },
    }


def qt_available() -> bool:
    try:
        import PySide6.QtWebEngineWidgets  # noqa: F401
        import PySide6.QtWidgets  # noqa: F401
    except Exception:
        return False
    return True


def gtk_available() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    try:
        _import_gi()
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("WebKit2", "4.1")
        from gi.repository import Gtk, WebKit2  # noqa: F401
    except Exception:
        logging.getLogger("tim.desktop").debug("GTK window unavailable", exc_info=True)
        return False
    return True


def _import_gi():
    try:
        import gi
    except ImportError:
        system = Path("/usr/lib/python3/dist-packages")
        if (system / "gi").is_dir() and str(system) not in sys.path:
            sys.path.append(str(system))
        import gi
    return gi


def run_qt(origin: str, bridge: InstanceBridge, screenshot: Path | None) -> int:
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QAction, QIcon, QKeySequence
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QMessageBox

    port = int(origin.rsplit(":", 1)[-1])
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("tim")
    app.setApplicationDisplayName(APP_SHORT)
    app.setDesktopFileName("TIM")
    icon_path = settings.static_dir / "icons" / "icon-512.png"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    profile = QWebEngineProfile("tim", app)
    profile.setPersistentStoragePath(str(settings.data_dir / "desktop-profile"))
    profile.setCachePath(str(settings.data_dir / "desktop-cache"))
    script = QWebEngineScript()
    script.setName("tim-desktop")
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setRunsOnSubFrames(False)
    script.setSourceCode(BOOT_SCRIPT)
    profile.scripts().insert(script)

    class Page(QWebEnginePage):
        def acceptNavigationRequest(self, url, _nav_type, _is_main_frame):  # noqa: N802
            if is_app_url(url.toString(), port):
                return True
            return False

        def createWindow(self, _kind):  # noqa: N802
            fresh = Page(profile, self)
            fresh.urlChanged.connect(lambda url: self.setUrl(url))
            return fresh

    window = QMainWindow()
    window.setWindowTitle(APP_SHORT)
    window.resize(1440, 900)
    window.setMinimumSize(960, 640)
    view = QWebEngineView(window)
    page = Page(profile, view)
    view.setPage(page)
    window.setCentralWidget(view)

    def go(path: str) -> None:
        view.setUrl(QUrl(origin + path))

    file_menu = window.menuBar().addMenu("File")
    library = QAction("Library", window)
    library.setShortcut(QKeySequence("Ctrl+L"))
    library.triggered.connect(lambda: go("/"))
    settings_action = QAction("Settings", window)
    settings_action.setShortcut(QKeySequence("Ctrl+,"))
    settings_action.triggered.connect(lambda: go("/settings"))
    quit_action = QAction("Quit", window)
    quit_action.setShortcut(QKeySequence("Ctrl+Q"))
    quit_action.triggered.connect(window.close)
    file_menu.addAction(library)
    file_menu.addAction(settings_action)
    file_menu.addSeparator()
    file_menu.addAction(quit_action)

    view_menu = window.menuBar().addMenu("View")
    back = QAction("Back", window)
    back.setShortcut(QKeySequence("Alt+Left"))
    back.triggered.connect(view.back)
    reload_action = QAction("Reload", window)
    reload_action.setShortcut(QKeySequence("Ctrl+R"))
    reload_action.triggered.connect(view.reload)
    zoom_in = QAction("Zoom in", window)
    zoom_in.setShortcut(QKeySequence("Ctrl++"))
    zoom_out = QAction("Zoom out", window)
    zoom_out.setShortcut(QKeySequence("Ctrl+-"))
    zoom_reset = QAction("Actual size", window)
    zoom_reset.setShortcut(QKeySequence("Ctrl+0"))

    def set_zoom(delta: float | None) -> None:
        current = view.zoomFactor()
        view.setZoomFactor(1.0 if delta is None else max(0.5, min(2.0, current + delta)))

    zoom_in.triggered.connect(lambda: set_zoom(0.1))
    zoom_out.triggered.connect(lambda: set_zoom(-0.1))
    zoom_reset.triggered.connect(lambda: set_zoom(None))
    for action in (back, reload_action, zoom_in, zoom_out, zoom_reset):
        view_menu.addAction(action)

    def show_update_result(result: dict) -> None:
        updates.setEnabled(True)
        window.statusBar().clearMessage()
        text = update_text(result)
        if result.get("ok"):
            QMessageBox.information(window, APP_SHORT, text)
        else:
            QMessageBox.warning(window, APP_SHORT, text)

    def show_about() -> None:
        QMessageBox.information(window, APP_SHORT, f"T.I.M. {version.version_string()}")

    def check_updates() -> None:
        updates.setEnabled(False)
        window.statusBar().showMessage("Checking GitHub...")

        def work() -> None:
            result = version.check_for_updates()
            QTimer.singleShot(0, window, lambda: show_update_result(result))

        threading.Thread(target=work, name="tim-update-check", daemon=True).start()

    help_menu = window.menuBar().addMenu("Help")
    about_action = QAction("About T.I.M.", window)
    about_action.triggered.connect(show_about)
    updates = QAction("Check for updates", window)
    updates.setShortcut(QKeySequence("Ctrl+U"))
    updates.triggered.connect(check_updates)
    help_menu.addAction(about_action)
    help_menu.addAction(updates)

    def on_download(item) -> None:
        suggested = item.suggestedFileName() or "download"
        path, _selected = QFileDialog.getSaveFileName(window, "Save", suggested)
        if not path:
            item.cancel()
            return
        target = Path(path)
        item.setDownloadDirectory(str(target.parent))
        item.setDownloadFileName(target.name)
        item.accept()

    profile.downloadRequested.connect(on_download)
    view.titleChanged.connect(lambda title: window.setWindowTitle(title or APP_SHORT))

    def raise_window() -> None:
        window.showNormal()
        window.raise_()
        window.activateWindow()

    timer = QTimer(window)
    timer.timeout.connect(lambda: bridge.poll() and raise_window())
    timer.start(200)

    grabbed = {"done": False}

    def maybe_grab(_ok: bool = True) -> None:
        if screenshot is None or grabbed["done"]:
            return
        grabbed["done"] = True

        def shoot() -> None:
            window.grab().save(str(screenshot))
            window.close()

        QTimer.singleShot(900, shoot)

    view.loadFinished.connect(maybe_grab)
    window.show()
    go("/")
    code = app.exec()
    if code != 0 and screenshot is not None and not screenshot.is_file():
        QMessageBox.critical(None, APP_SHORT, "The window closed before the first page loaded.")
    return int(code)


def run_gtk(origin: str, bridge: InstanceBridge, screenshot: Path | None) -> int:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gdk, GLib, Gtk, WebKit2

    GLib.set_prgname("tim")
    GLib.set_application_name(APP_SHORT)
    port = int(origin.rsplit(":", 1)[-1])

    win = Gtk.Window(title=APP_SHORT)
    win.set_default_size(1440, 900)
    icon_path = settings.static_dir / "icons" / "icon-512.png"
    if icon_path.is_file():
        win.set_icon_from_file(str(icon_path))
    try:
        Gdk.set_program_class("tim")
    except Exception:
        pass

    view = WebKit2.WebView()
    web_settings = view.get_settings()
    web_settings.set_enable_javascript(True)
    web_settings.set_enable_webgl(True)
    web_settings.set_javascript_can_access_clipboard(True)
    manager = view.get_user_content_manager()
    manager.add_script(
        WebKit2.UserScript(
            BOOT_SCRIPT,
            WebKit2.UserContentInjectedFrames.TOP_FRAME,
            WebKit2.UserScriptInjectionTime.START,
            None,
            None,
        )
    )

    def on_decide(_view, decision, decision_type):
        if decision_type not in {
            WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
            WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION,
        }:
            return False
        uri = decision.get_navigation_action().get_request().get_uri()
        if decision_type == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
            if is_app_url(uri, port):
                view.load_uri(uri)
            decision.ignore()
            return True
        if uri and not is_app_url(uri, port):
            decision.ignore()
            return True
        return False

    def on_create(_view, navigation):
        uri = navigation.get_request().get_uri()
        if is_app_url(uri, port):
            view.load_uri(uri)
        return None

    view.connect("decide-policy", on_decide)
    view.connect("create", on_create)
    view.connect("notify::title", lambda widget, _pspec: win.set_title(widget.get_title() or APP_SHORT))

    def on_download(_context, download):
        from urllib.parse import urlparse

        name = Path(urlparse(download.get_request().get_uri()).path).name or "download"
        chooser = Gtk.FileChooserNative.new("Save", win, Gtk.FileChooserAction.SAVE, "_Save", "_Cancel")
        chooser.set_current_name(name)
        if chooser.run() != Gtk.ResponseType.ACCEPT or not chooser.get_filename():
            download.cancel()
            return
        download.set_destination(Path(chooser.get_filename()).resolve().as_uri())

    view.get_context().connect("download-started", on_download)

    accel = Gtk.AccelGroup()
    win.add_accel_group(accel)
    bar = Gtk.MenuBar()

    def action(label: str, callback, key=None, mods=None):
        item = Gtk.MenuItem.new_with_label(label)
        item.connect("activate", lambda *_args: callback())
        if key is not None:
            item.add_accelerator(
                "activate",
                accel,
                key,
                mods if mods is not None else Gdk.ModifierType.CONTROL_MASK,
                Gtk.AccelFlags.VISIBLE,
            )
        return item

    file_menu = Gtk.Menu()
    file_root = Gtk.MenuItem.new_with_label("File")
    file_root.set_submenu(file_menu)
    file_menu.append(action("Library", lambda: view.load_uri(origin + "/"), Gdk.KEY_l))
    file_menu.append(action("Settings", lambda: view.load_uri(origin + "/settings"), Gdk.KEY_comma))
    file_menu.append(Gtk.SeparatorMenuItem())
    file_menu.append(action("Quit", lambda: finish(), Gdk.KEY_q))

    zoom = {"value": 1.0}

    def set_zoom(delta: float | None) -> None:
        zoom["value"] = 1.0 if delta is None else max(0.5, min(2.0, zoom["value"] + (delta or 0)))
        view.set_zoom_level(zoom["value"])

    view_menu = Gtk.Menu()
    view_root = Gtk.MenuItem.new_with_label("View")
    view_root.set_submenu(view_menu)
    view_menu.append(action("Back", view.go_back, Gdk.KEY_Left, Gdk.ModifierType.MOD1_MASK))
    view_menu.append(action("Reload", view.reload, Gdk.KEY_r))
    view_menu.append(action("Zoom in", lambda: set_zoom(0.1), Gdk.KEY_plus))
    view_menu.append(action("Zoom out", lambda: set_zoom(-0.1), Gdk.KEY_minus))
    view_menu.append(action("Actual size", lambda: set_zoom(None), Gdk.KEY_0))
    def show_update_result(result: dict) -> bool:
        dialog = Gtk.MessageDialog(
            transient_for=win,
            modal=True,
            message_type=Gtk.MessageType.INFO if result.get("ok") else Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.OK,
            text=update_text(result),
        )
        dialog.run()
        dialog.destroy()
        return False

    def check_updates(*_args) -> None:
        def work() -> None:
            result = version.check_for_updates()
            GLib.idle_add(show_update_result, result)

        threading.Thread(target=work, name="tim-update-check", daemon=True).start()

    def show_about(*_args) -> None:
        dialog = Gtk.MessageDialog(
            transient_for=win,
            modal=True,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
            text=f"T.I.M. {version.version_string()}",
        )
        dialog.run()
        dialog.destroy()

    help_menu = Gtk.Menu()
    help_root = Gtk.MenuItem.new_with_label("Help")
    help_root.set_submenu(help_menu)
    help_menu.append(action("About T.I.M.", show_about))
    help_menu.append(action("Check for updates", check_updates, Gdk.KEY_u))
    bar.append(help_root)
    bar.append(file_root)
    bar.append(view_root)
    bar.show_all()

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.pack_start(bar, False, False, 0)
    box.pack_start(view, True, True, 0)
    win.add(box)

    def on_raise_timer():
        if bridge.poll():
            win.present()
        return True

    GLib.timeout_add(200, on_raise_timer)

    def finish(*_args):
        # WebKitGTK faults inside its C++ destructors when CPython shuts down.
        import os

        os._exit(0)

    grabbed = {"done": False}

    def on_load(_view, event):
        if screenshot is None or grabbed["done"] or event != WebKit2.LoadEvent.FINISHED:
            return
        grabbed["done"] = True

        def shoot():
            gdk_win = win.get_window()
            width, height = win.get_size()
            if gdk_win is not None and width and height:
                pix = Gdk.pixbuf_get_from_window(gdk_win, 0, 0, width, height)
                if pix is not None:
                    screenshot.parent.mkdir(parents=True, exist_ok=True)
                    pix.savev(str(screenshot), "png", [], [])
            finish()
            return False

        GLib.timeout_add(900, shoot)

    view.connect("load-changed", on_load)
    win.connect("delete-event", finish)
    win.show_all()
    view.load_uri(origin + "/")
    Gtk.main()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Telemetry and Interface Module (T.I.M.)")
    parser.add_argument("--screenshot", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    copied = settings.migrate_checkout_data()
    if copied is not None:
        print(f"Copied the old checkout data folder to {copied}. The old folder was left as it was.", file=sys.stderr)

    bridge = InstanceBridge(settings.data_dir)
    if not bridge.claim():
        return 0
    port, owned = pick_port()
    server = LocalServer(port, owned)
    try:
        server.start()
    except Exception as exc:
        bridge.close()
        print(f"{APP_SHORT} could not start: {exc}", file=sys.stderr)
        return 1
    try:
        if qt_available():
            code = run_qt(server.origin, bridge, args.screenshot)
        elif gtk_available():
            code = run_gtk(server.origin, bridge, args.screenshot)
        else:
            print(
                "T.I.M. needs a desktop window.\n"
                "Windows: .venv\\Scripts\\python -m pip install -r requirements-desktop.txt\n"
                "Linux: install PySide6, or GTK 3 with WebKitGTK 4.1 (gir1.2-webkit2-4.1).",
                file=sys.stderr,
            )
            code = 1
    finally:
        server.stop()
        bridge.close()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
