"""Shared pytest fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def tmp_workspace_root(tmp_path: Path) -> Path:
    """A fresh workspace root under pytest's tmp_path."""
    root = tmp_path / "workspaces"
    root.mkdir()
    return root


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    """Strip SAGENTCLAW_* env vars so tests run in a clean configuration."""
    for key in (
        "SAGENTCLAW_REDIS_URL",
        "SAGENTCLAW_WORKSPACE_ROOT",
        "SAGENTCLAW_LOG_FILE",
        "SAGENTCLAW_LOG_LEVEL",
        "SAGENTCLAW_DEFAULT_PROVIDER",
        "SAGENTCLAW_DEFAULT_MODEL",
        "SAGENTCLAW_INSTANCE_ID",
        "SAGENTCLAW_INSTANCE_COUNT",
    ):
        monkeypatch.delenv(key, raising=False)
    # Point log file at tmp so tests never write to the user's home.
    monkeypatch.setenv("SAGENTCLAW_LOG_FILE", str(tmp_path / "sagentclaw.log"))
