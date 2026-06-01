"""Config loader precedence: defaults < json < env < overrides."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sagentclaw.config import load_settings
from sagentclaw.utils.errors import ConfigError


def test_defaults(tmp_path: Path) -> None:
    settings = load_settings(tmp_path / "does-not-exist.json")
    assert settings.redis_url == "redis://localhost:6379/0"
    assert settings.default_provider == "anthropic"
    assert settings.instance_id == 0
    assert settings.instance_count == 1


def test_json_overrides_defaults(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({
            "redis_url": "redis://example:6390/3",
            "default_provider": "openai",
        }),
        encoding="utf-8",
    )
    settings = load_settings(cfg)
    assert settings.redis_url == "redis://example:6390/3"
    assert settings.default_provider == "openai"


def test_env_overrides_json(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"redis_url": "redis://json:6379/0"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("SAGENTCLAW_REDIS_URL", "redis://env:6379/0")
    settings = load_settings(cfg)
    assert settings.redis_url == "redis://env:6379/0"


def test_explicit_override_wins(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SAGENTCLAW_LOG_LEVEL", "WARNING")
    settings = load_settings(
        tmp_path / "missing.json",
        overrides={"log_level": "DEBUG"},
    )
    assert settings.log_level == "DEBUG"


def test_invalid_json_raises(tmp_path: Path) -> None:
    cfg = tmp_path / "bad.json"
    cfg.write_text("{ not valid }\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(cfg)


def test_sharding_validation(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_settings(
            tmp_path / "missing.json",
            overrides={"instance_id": 3, "instance_count": 2},
        )


def test_providers_block_parsed(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({
            "default_provider": "vllm",
            "default_model": "qwen36",
            "providers": {
                "vllm": {
                    "api_key": "EMPTY",
                    "api_base": "http://localhost:11111/v1",
                }
            },
        }),
        encoding="utf-8",
    )
    settings = load_settings(cfg)
    entry = settings.provider_config("vllm")
    assert entry is not None
    assert entry.api_key == "EMPTY"
    assert entry.api_base == "http://localhost:11111/v1"
