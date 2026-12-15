"""CI workflows, ruff config, Docker image, and compose file for headless T.I.M."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_dockerfile_is_a_lean_headless_server_with_a_data_volume():
    text = read("Dockerfile")
    assert "FROM python:3.13-slim" in text
    assert "TIM_DATA_DIR=/data" in text
    assert "requirements.txt" in text
    assert "requirements-desktop.txt" not in text
    assert "PySide6" not in text
    assert "COPY app ./app" in text
    assert "COPY scripts ./scripts" in text
    assert "COPY . " not in text and "COPY . ." not in text
    assert "USER tim" in text and "useradd" in text
    assert 'VOLUME ["/data"]' in text
    assert "EXPOSE 8844" in text
    assert "HEALTHCHECK" in text
    assert "http://127.0.0.1:8844/api/health" in text
    assert '"uvicorn"' in text and "app.main:app" in text and '"8844"' in text


def test_dockerignore_keeps_local_state_out_of_the_image():
    text = read(".dockerignore")
    for item in (".git", ".venv", "dist", "build", "data", "tests", "worktrees"):
        assert item in text.splitlines(), item


def test_compose_runs_tim_with_a_persistent_volume_and_optional_ollama():
    text = read("docker-compose.yml")
    assert "services:" in text
    assert "  tim:" in text
    assert '"8844:8844"' in text
    assert "tim-data:/data" in text
    assert "TIM_DATA_DIR: /data" in text
    assert "  ollama:" in text
    assert 'profiles: ["ollama"]' in text
    assert "ollama/ollama" in text
    assert "ollama-data:/root/.ollama" in text
    assert "volumes:" in text and "tim-data:" in text and "ollama-data:" in text
    assert not any(line.startswith("version:") for line in text.splitlines())


def test_ci_workflow_lints_and_tests_on_ubuntu_and_windows():
    text = read(".github/workflows/ci.yml")
    assert "ubuntu-latest" in text
    assert "windows-latest" in text
    assert "push:" in text
    assert "pull_request:" in text
    assert "ruff check ." in text
    assert "pip install ruff" in text
    assert "python -m pytest -q" in text
    assert "requirements.txt" in text
    assert "matrix.os" in text


def test_windows_packaging_runs_only_on_version_tags_or_dispatch():
    text = read(".github/workflows/windows.yml")
    assert 'tags: ["v*"]' in text
    assert "if: github.event_name == 'workflow_dispatch' || (github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v'))" in text
    assert "if: github.event_name != 'pull_request'" not in text
    # The lightweight test and window-start job stays available for main and PRs.
    assert "runs-on: windows-latest" in text


def test_ruff_config_exists_and_keeps_error_rules():
    text = read("ruff.toml")
    assert 'target-version = "py312"' in text
    assert 'select = ["E4", "E7", "E9", "F"]' in text
    assert "extend-exclude" in text
