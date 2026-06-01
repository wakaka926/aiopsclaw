"""Runtime path helpers bound to the active workspace.

The ported sagentclaw tools were written against a global workspace
singleton. Our architecture binds workspaces per-session; the tool
layer therefore reads from a contextvar we set before running each
turn. :func:`set_active_workspace` is the hook the runner uses.
"""

from __future__ import annotations

from contextvars import ContextVar
from pathlib import Path

_active_workspace: ContextVar[Path | None] = ContextVar("_active_workspace", default=None)


def set_active_workspace(workspace: Path | None):
    """Bind the active workspace for the current task. Returns a token
    callers can pass to :func:`reset_active_workspace` for cleanup."""
    return _active_workspace.set(workspace)


def reset_active_workspace(token) -> None:  # type: ignore[no-untyped-def]
    _active_workspace.reset(token)


def get_workspace_path(workspace: str | None = None) -> Path:
    """Return the active workspace directory.

    An explicit ``workspace`` argument wins (mainly for tests); otherwise
    we read the contextvar set by the runner. When neither is available,
    fall back to ``~/.sagentclaw/workspaces/default`` so stand-alone
    tool unit tests still work.
    """
    if workspace is not None:
        return Path(workspace).expanduser()
    active = _active_workspace.get()
    if active is not None:
        return active
    fallback = Path.home() / ".sagentclaw" / "workspaces" / "default"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def get_media_dir(channel: str | None = None) -> Path:
    """Per-workspace media directory, optionally namespaced per channel."""
    base = get_workspace_path() / "media"
    target = base / channel if channel else base
    target.mkdir(parents=True, exist_ok=True)
    return target


def get_runtime_subdir(name: str) -> Path:
    path = get_workspace_path() / name
    path.mkdir(parents=True, exist_ok=True)
    return path
