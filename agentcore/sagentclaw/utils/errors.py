"""Project-wide exception hierarchy.

All SAgentClaw-specific errors inherit from :class:`SAgentError` so callers
can catch the whole family with one except clause.
"""

from __future__ import annotations


class SAgentError(Exception):
    """Base class for all SAgentClaw exceptions."""


class ConfigError(SAgentError):
    """Raised when configuration is missing, malformed, or inconsistent."""


class WorkspaceViolation(SAgentError):
    """Raised when a tool attempts to access paths outside the active workspace."""

    def __init__(self, attempted_path: str, workspace: str) -> None:
        super().__init__(
            f"path {attempted_path!r} is outside workspace {workspace!r}"
        )
        self.attempted_path = attempted_path
        self.workspace = workspace


class SessionNotFound(SAgentError):
    """Raised when a session key cannot be resolved to an on-disk session file."""

    def __init__(self, session_key: str) -> None:
        super().__init__(f"session not found: {session_key!r}")
        self.session_key = session_key


class BusUnavailable(SAgentError):
    """Raised when the Redis Streams bus is unreachable or misconfigured."""
