#!/usr/bin/env bash
# Install Telemetry and Interface Module (T.I.M.) for this user: launcher, menu entry, desktop shortcut.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
APP_DIR="${HOME}/.local/share/applications"
ICON_ROOT="${HOME}/.local/share/icons/hicolor"
DESKTOP_DIR="${HOME}/Desktop"
LAUNCHER="${BIN_DIR}/tim"
ICON_PATH="${ICON_ROOT}/512x512/apps/tim.png"

mkdir -p "$BIN_DIR" "$APP_DIR" "$DESKTOP_DIR"
sed "s|__TIM_ROOT__|${ROOT}|g" "${ROOT}/scripts/tim-launch" > "$LAUNCHER"
chmod 755 "$LAUNCHER"

"${ROOT}/.venv/bin/python" "${ROOT}/scripts/make_icon.py"
"${ROOT}/.venv/bin/python" - <<PY
from pathlib import Path
from PIL import Image
root = Path("${ICON_ROOT}")
master = Image.open("${ROOT}/app/static/icons/icon-512.png")
for size in (512, 256, 128, 64, 48):
    dest = root / f"{size}x{size}" / "apps"
    dest.mkdir(parents=True, exist_ok=True)
    master.resize((size, size), Image.Resampling.LANCZOS).save(dest / "tim.png")
print("icons installed")
PY

render_desktop() {
  sed -e "s|__TIM_BIN__|${LAUNCHER}|g" -e "s|__TIM_ICON__|${ICON_PATH}|g" \
    "${ROOT}/packaging/TIM.desktop"
}

render_desktop > "${APP_DIR}/TIM.desktop"
chmod 644 "${APP_DIR}/TIM.desktop"

render_desktop > "${DESKTOP_DIR}/TIM.desktop"
chmod 755 "${DESKTOP_DIR}/TIM.desktop"
if command -v gio >/dev/null 2>&1; then
  gio set "${DESKTOP_DIR}/TIM.desktop" metadata::trusted true || true
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APP_DIR" || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "${ICON_ROOT}" >/dev/null 2>&1 || true
fi

echo "Launcher: ${LAUNCHER}"
echo "Menu:     ${APP_DIR}/TIM.desktop"
echo "Desktop:  ${DESKTOP_DIR}/TIM.desktop"
echo "Icon:     ${ICON_PATH}"
