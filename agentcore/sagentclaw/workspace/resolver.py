"""Workspace resolution and path safety.

Each user lives inside an isolated directory tree::

    {workspace_root}/{channel}/{user_id}/workspace/

The workspace contains the user's session files, memory files (MEMORY.md,
history.jsonl), skill definitions, and other runtime artifacts. No operation
may escape this subtree — the rest of the filesystem is unreachable by the
agent's tools.
"""

from __future__ import annotations

from pathlib import Path

from filelock import FileLock

from sagentclaw.workspace.templates import TEMPLATES


class WorkspaceViolation(Exception):
    """Raised when a path resolves outside its user's workspace."""

    def __init__(self, attempted: Path, workspace: Path) -> None:
        super().__init__(f"{attempted} is outside workspace {workspace}")
        self.attempted = attempted
        self.workspace = workspace


class WorkspaceResolver:
    """Translate (channel, user_id) → absolute workspace path."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def resolve(self, channel: str, user_id: str) -> Path:
        """Absolute path to the user's workspace. Creates the directory
        and seeds template files on first access."""
        workspace = self._root / channel / user_id / "workspace"
        self._ensure_exists(workspace, channel, user_id)
        return workspace

    def check(self, path: Path, workspace: Path) -> None:
        """Raise WorkspaceViolation if ``path`` escapes ``workspace``."""
        resolved = path.resolve()
        try:
            resolved.relative_to(workspace)
        except ValueError:
            raise WorkspaceViolation(resolved, workspace)

    def _ensure_exists(self, workspace: Path, channel: str, user_id: str) -> None:
        marker = workspace / ".initialized"
        if marker.exists():
            return
        # Lock file lives at the resolver root which is guaranteed to exist;
        # lock name encodes (channel, user_id) so different users don't serialize.
        safe = f"{channel}__{user_id}".replace("/", "_")
        lock_path = self._root / f".init-{safe}.lock"
        with FileLock(str(lock_path), timeout=10):
            if marker.exists():
                return
            workspace.mkdir(parents=True, exist_ok=True)
            (workspace / "memory").mkdir(exist_ok=True)
            (workspace / "sessions").mkdir(exist_ok=True)
            # User-specific skills live here; builtin skills stay in the
            # package and are layered on top by SkillsLoader. User skills
            # of the same name shadow builtins.
            (workspace / "skills").mkdir(exist_ok=True)
            for name, content in TEMPLATES.items():
                target = workspace / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            marker.touch()


def make_session_key(channel: str, user_id: str, session_id: str) -> str:
    """Canonical session key used across the system."""
    return f"{channel}:{user_id}:{session_id}"


def parse_session_key(key: str) -> tuple[str, str, str]:
    """Inverse of make_session_key. Raises ValueError if malformed."""
    parts = key.split(":", 2)
    if len(parts) != 3:
        raise ValueError(f"invalid session key: {key!r}")
    channel, user_id, session_id = parts
    if not channel or not user_id or not session_id:
        raise ValueError(f"invalid session key: {key!r}")
    return channel, user_id, session_id
