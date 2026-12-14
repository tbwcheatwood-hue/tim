# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-folder build for the T.I.M. Windows bundle.

Build from the checkout:

    powershell -ExecutionPolicy Bypass -File packaging\\build_windows.ps1

The bundle lands in dist\\TIM with T.I.M..exe inside. The app folder stays inside
the bundle; shop data lives in %LOCALAPPDATA%\\T.I.M.\\data (app/config.py).
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

CHECKOUT = Path(SPECPATH).resolve().parent
APP = CHECKOUT / "app"
ICON = APP / "static" / "icons" / "tim.ico"

datas = [
    (str(APP / "static"), "app/static"),
    (str(APP / "templates"), "app/templates"),
]

hiddenimports = []
hiddenimports += collect_submodules("app")
hiddenimports += collect_submodules("uvicorn")
hiddenimports += [
    # The window imports these inside run_qt, so name them for the analysis.
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtPrintSupport",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    # FastAPI form uploads and the garage websocket.
    "multipart",
    "websockets",
    "anyio",
]

a = Analysis(
    [str(CHECKOUT / "packaging" / "entry.py")],
    pathex=[str(CHECKOUT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "_pytest", "tkinter", "setuptools"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="T.I.M.",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON) if ICON.is_file() else None,
    version=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TIM",
)
