"""Smoke test: package imports and version string present."""

from __future__ import annotations


def test_package_imports() -> None:
    import sagentclaw

    assert isinstance(sagentclaw.__version__, str)
    assert sagentclaw.__version__


def test_cli_module_importable() -> None:
    from sagentclaw.cli.commands import app  # noqa: F401


def test_errors_hierarchy() -> None:
    from sagentclaw.utils.errors import (
        BusUnavailable,
        ConfigError,
        SAgentError,
        SessionNotFound,
        WorkspaceViolation,
    )

    assert issubclass(ConfigError, SAgentError)
    assert issubclass(WorkspaceViolation, SAgentError)
    assert issubclass(SessionNotFound, SAgentError)
    assert issubclass(BusUnavailable, SAgentError)
