"""Telemetry and Interface Module (T.I.M.) — runtime configuration."""

from __future__ import annotations

import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

# Files written by this marker record that the old checkout data/ was copied.
DATA_MARKER = ".copied-from-checkout"
# Rebuilt on demand, so they are not copied out of the checkout.
SKIP_ON_COPY = {"desktop-cache", "desktop-profile"}


def default_data_dir(root: Path) -> Path:
    """Windows keeps shop data outside the checkout, so a moved folder loses nothing."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
                            return Path(local) / "TIM" / "data"
    return root / "data"


class Settings:
    app_name = "Telemetry and Interface Module (T.I.M.)"
    app_short = "T.I.M."

    def __init__(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.data_dir = Path(os.environ.get("TIM_DATA_DIR") or default_data_dir(self.root)).expanduser()
        self.db_path = self.data_dir / "tim.db"
        self.upload_dir = self.data_dir / "uploads"
        self.model_dir = self.data_dir / "models3d"
        self.audio_dir = self.data_dir / "audio"
        self.static_dir = self.root / "app" / "static"
        self.template_dir = self.root / "app" / "templates"
        self.poll_hz = float(os.environ.get("TIM_OBD_HZ", "8"))
        self.ring_seconds = int(os.environ.get("TIM_RING_SECONDS", "300"))
        self.llm_base_url = os.environ.get("TIM_LLM_BASE_URL", "http://127.0.0.1:1234/v1")
        self.ollama_url = os.environ.get("TIM_OLLAMA_URL", "http://127.0.0.1:11434")
        self.llm_timeout = float(os.environ.get("TIM_LLM_TIMEOUT", "2.5"))
        self.whisper_model = os.environ.get("TIM_WHISPER_MODEL", "base.en")

    def migrate_checkout_data(self) -> Path | None:
        """Copy an old checkout data/ folder into the data folder, once. Returns the folder it used."""
        if os.environ.get("TIM_DATA_DIR"):
            return None
        legacy = self.root / "data"
        try:
            if legacy.resolve() == self.data_dir.resolve():
                return None
        except OSError:
            return None
        if not legacy.is_dir():
            return None
        try:
            if not any(legacy.iterdir()):
                return None
        except OSError:
            return None
        marker = self.data_dir / DATA_MARKER
        if marker.exists():
            return None
        self.data_dir.mkdir(parents=True, exist_ok=True)
        for item in legacy.iterdir():
            if item.name in SKIP_ON_COPY:
                continue
            target = self.data_dir / item.name
            try:
                if item.is_dir():
                    shutil.copytree(item, target, dirs_exist_ok=True)
                elif item.is_file():
                    shutil.copy2(item, target)
            except OSError:
                continue
        marker.write_text(
            f"Copied from {legacy} on {datetime.now().isoformat(timespec='seconds')}\n",
            encoding="utf-8",
        )
        return self.data_dir

    def data_dir_is_outside_checkout(self) -> bool:
        try:
            self.data_dir.resolve().relative_to(self.root.resolve())
        except (ValueError, OSError):
            return True
        return False


settings = Settings()
