"""Per-user permission evaluation.

Design (see docs/实施计划.md Phase 1.1):

- Permissions are stored as **explicit overrides** in ``tool_permissions``
  and ``skill_permissions``. Missing rows mean "default allow" (tools) or
  "default enabled" (skills). Workspace isolation is the safety boundary
  for the default-allow posture.
- ``tool_name`` entries may be literals or end with ``*`` for prefix
  matching. No other glob features — keeps the rule predictable and fast.
- Decisions are cached per user_id with a short TTL so the common path is
  one dict lookup. The :class:`InvalidationBus` evicts a user's cache
  entry when an admin changes that user's permissions.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from threading import Lock

from sqlalchemy.orm import Session, sessionmaker

from sagentclaw.users.db import session_scope
from sagentclaw.users.invalidation import InvalidationBus, LocalInvalidationBus
from sagentclaw.users.models import SkillPermission, ToolPermission

DEFAULT_CACHE_TTL_SECONDS = 30.0


@dataclass
class _UserPermissions:
    """Snapshot of one user's permission rows, pre-split for fast checks."""

    tool_deny_exact: set[str] = field(default_factory=set)
    tool_allow_exact: set[str] = field(default_factory=set)
    tool_deny_prefix: list[str] = field(default_factory=list)
    tool_allow_prefix: list[str] = field(default_factory=list)
    disabled_skills: set[str] = field(default_factory=set)
    loaded_at: float = 0.0


def _split_pattern(pattern: str) -> tuple[str, bool]:
    """Return (value, is_prefix). ``foo*`` → ("foo", True); ``foo`` → ("foo", False)."""
    if pattern.endswith("*"):
        return pattern[:-1], True
    return pattern, False


class PermissionPolicy:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        cache_ttl: float = DEFAULT_CACHE_TTL_SECONDS,
        invalidation_bus: InvalidationBus | None = None,
    ) -> None:
        self._factory = session_factory
        self._ttl = cache_ttl
        self._cache: dict[str, _UserPermissions] = {}
        self._lock = Lock()
        self._bus = invalidation_bus or LocalInvalidationBus()
        self._bus.subscribe(self._on_invalidation)

    def can_use_tool(self, user_id: str, tool_name: str) -> bool:
        perms = self._get(user_id)
        if tool_name in perms.tool_deny_exact:
            return False
        if any(tool_name.startswith(p) for p in perms.tool_deny_prefix):
            return False
        # explicit allow rows exist but have no semantic meaning unless a
        # deny would otherwise hit them; with default-allow, "allow" is
        # redundant. We still record them in case Phase 4 wants to flip
        # the default to deny for specific tool namespaces.
        return True

    def enabled_skills(self, user_id: str, all_skills: set[str]) -> set[str]:
        disabled = self._get(user_id).disabled_skills
        return all_skills - disabled

    def invalidate(self, user_id: str) -> None:
        """Evict one user's cache entry. Called by the invalidation bus."""
        with self._lock:
            self._cache.pop(user_id, None)

    def _on_invalidation(self, user_id: str) -> None:
        self.invalidate(user_id)

    def _get(self, user_id: str) -> _UserPermissions:
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(user_id)
            if cached is not None and (now - cached.loaded_at) < self._ttl:
                return cached
        perms = self._load(user_id)
        perms.loaded_at = now
        with self._lock:
            self._cache[user_id] = perms
        return perms

    def _load(self, user_id: str) -> _UserPermissions:
        perms = _UserPermissions()
        with session_scope(self._factory) as s:
            tool_rows = (
                s.query(ToolPermission).filter(ToolPermission.user_id == user_id).all()
            )
            skill_rows = (
                s.query(SkillPermission).filter(SkillPermission.user_id == user_id).all()
            )
        for row in tool_rows:
            value, is_prefix = _split_pattern(row.tool_name)
            bucket_exact, bucket_prefix = (
                (perms.tool_deny_exact, perms.tool_deny_prefix)
                if row.effect == "deny"
                else (perms.tool_allow_exact, perms.tool_allow_prefix)
            )
            if is_prefix:
                bucket_prefix.append(value)
            else:
                bucket_exact.add(value)
        for row in skill_rows:
            if not row.enabled:
                perms.disabled_skills.add(row.skill_name)
        return perms
