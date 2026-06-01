"""Settings loader (JSON-based).

Precedence (lowest to highest):

1. Schema defaults
2. JSON file (``~/.sagentclaw/config.json`` by default, or a path supplied
   explicitly by the caller / CLI)
3. Environment variables (``SAGENTCLAW_*``)
4. Explicit overrides passed into :func:`load_settings` (usually CLI flags)

The JSON schema is flat — all keys live at the top level and map 1:1
to :class:`sagentclaw.config.schema.Settings` fields. Nested blocks
(``providers``, ``tools``, ``api``, etc.) are preserved via the
``extra`` mechanism on :class:`Settings` and re-exposed through helper
accessors like :meth:`Settings.provider_config`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from sagentclaw.config.schema import Settings
from sagentclaw.utils.errors import ConfigError

DEFAULT_CONFIG_PATH = Path.home() / ".sagentclaw" / "config.json"
_ENV_PREFIX = Settings.model_config.get("env_prefix", "SAGENTCLAW_")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ConfigError(f"failed to read config file {path}: {exc}") from exc

    if not raw.strip():
        return {}

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigError(f"config file {path} must contain a JSON object at the top level")
    return data


def load_settings(
    config_path: Path | None = None,
    *,
    overrides: dict[str, Any] | None = None,
) -> Settings:
    """Build a :class:`Settings` instance using the documented precedence order."""
    path = config_path or DEFAULT_CONFIG_PATH
    json_values = _read_json(path)

    # Environment outranks JSON file. pydantic-settings honours env vars
    # automatically, but kwargs passed to ``Settings()`` take precedence
    # over env, so we drop JSON keys shadowed by env.
    json_values = {
        k: v
        for k, v in json_values.items()
        if f"{_ENV_PREFIX}{k.upper()}" not in os.environ
    }

    merged: dict[str, Any] = {**json_values}
    if overrides:
        merged.update({k: v for k, v in overrides.items() if v is not None})

    try:
        settings = Settings(**merged)
    except Exception as exc:
        raise ConfigError(f"invalid configuration: {exc}") from exc

    return settings
