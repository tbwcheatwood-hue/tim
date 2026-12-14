"""Telemetry and Interface Module (T.I.M.) test isolation."""

import os
import tempfile

os.environ["TIM_DATA_DIR"] = tempfile.mkdtemp(prefix="tim-pytest-")
# The simulator is a test fixture only: the running app refuses to start it.
os.environ["TIM_TEST_SIMULATOR"] = "1"
os.environ["TIM_LLM_BASE_URL"] = "http://127.0.0.1:9"
os.environ["TIM_OLLAMA_URL"] = "http://127.0.0.1:9"
os.environ["TIM_LLM_TIMEOUT"] = "0.2"

import pytest
from fastapi.testclient import TestClient

from app.db import reset_db
from app.main import app
from app.services.extensions.obd import manager


@pytest.fixture()
def client():
    reset_db()
    manager.reset()
    with TestClient(app) as test_client:
        yield test_client
        manager.reset()
