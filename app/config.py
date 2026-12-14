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
        # Optional, separately installed Honda bridge. Empty means generic OBD-II only.
        self.honda_provider = os.environ.get("TIM_HONDA_PROVIDER", "").strip()
        self.ollama_url = os.environ.get("TIM_OLLAMA_URL", "http://127.0.0.1:11434")
        self.llm_timeout = float(os.environ.get("TIM_LLM_TIMEOUT", "2.5"))
        self.whisper_model = os.environ.get("TIM_WHISPER_MODEL", "base.en")

        # Garage voice pipeline. The mode is push_to_talk or hands_free_wake;
        # the floor is a dBFS gate calibrated against a 2 s ambient sample.
        self.voice_mode = os.environ.get("TIM_VOICE_MODE", "push_to_talk")
        self.wake_phrase = os.environ.get("TIM_WAKE_PHRASE", "hey tim")
        self.vad_floor_dbfs = float(os.environ.get("TIM_VAD_FLOOR_DBFS", "-42"))
        self.vad_hangover_ms = int(os.environ.get("TIM_VAD_HANGOVER_MS", "600"))
        self.ambient_sample_seconds = float(os.environ.get("TIM_AMBIENT_SECONDS", "2.0"))

        # Telemetry recorder: flush after this many samples or this many seconds.
        self.record_sample_batch = int(os.environ.get("TIM_RECORD_BATCH", "20"))
        self.record_flush_seconds = float(os.environ.get("TIM_RECORD_FLUSH_SECONDS", "0.5"))

        # Upload guards. A phone photo and a service PDF both arrive through the
        # same upload endpoints, so each one gets its own ceiling.
        self.max_pdf_bytes = int(float(os.environ.get("TIM_MAX_PDF_MB", "64")) * 1024 * 1024)
        self.max_model_bytes = int(float(os.environ.get("TIM_MAX_MODEL_MB", "50")) * 1024 * 1024)
        self.max_photo_bytes = int(float(os.environ.get("TIM_MAX_PHOTO_MB", "12")) * 1024 * 1024)
        self.max_audio_bytes = int(float(os.environ.get("TIM_MAX_AUDIO_MB", "8")) * 1024 * 1024)


settings = Settings()
