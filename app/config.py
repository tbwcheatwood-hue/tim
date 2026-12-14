"""Telemetry and Interface Module (T.I.M.) — runtime configuration."""

from __future__ import annotations

import os
from pathlib import Path


class Settings:
    app_name = "Telemetry and Interface Module (T.I.M.)"
    app_short = "T.I.M."

    def __init__(self) -> None:
        self.root = Path(__file__).resolve().parents[1]
        self.data_dir = Path(os.environ.get("TIM_DATA_DIR", self.root / "data"))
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


settings = Settings()
