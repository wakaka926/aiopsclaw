"""Per-turn workspace ContextVar for multi-user isolation."""

from contextvars import ContextVar
from pathlib import Path
from typing import Any, overload

_active_workspace: ContextVar[Path | None] = ContextVar("_active_workspace", default=None)
_extra_allowed_dirs: ContextVar[list[Path]] = ContextVar("_extra_allowed_dirs", default=[])


@overload
def current_workspace(fallback: Path) -> Path: ...
@overload
def current_workspace(fallback: None) -> Path | None: ...


def current_workspace(fallback: Path | None = None) -> Path | None:
    """Return the active per-turn workspace, or fallback if none is set."""
    return _active_workspace.get() or fallback


def bind_workspace(path: Path) -> Any:
    """Set the active workspace for the current async context. Returns a reset token."""
    return _active_workspace.set(path)


def reset_workspace(token: Any) -> None:
    """Reset the workspace ContextVar to its previous value."""
    _active_workspace.reset(token)


def current_extra_allowed_dirs() -> list[Path]:
    return _extra_allowed_dirs.get()


def bind_extra_allowed_dirs(dirs: list[Path]) -> Any:
    return _extra_allowed_dirs.set(dirs)


def reset_extra_allowed_dirs(token: Any) -> None:
    _extra_allowed_dirs.reset(token)
