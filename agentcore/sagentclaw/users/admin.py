"""Admin operations on users, permissions, identities, sessions.

Thin service layer shared between the admin CLI and (eventually) an
HTTP admin panel. Every function takes the sqlalchemy
:class:`sessionmaker` (or a ready-made engine via :func:`create_users_engine`)
so the caller stays in charge of DB lifecycle.

These helpers also publish permission-invalidation events when a
permission change would otherwise be hidden behind the 30s TTL cache —
that way admin changes take effect on the next inbound message instead
of five clicks later.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from sagentclaw.users.db import session_scope
from sagentclaw.users.models import (
    Identity,
    SessionIndex,
    SkillPermission,
    ToolPermission,
    User,
)

InvalidatePublisher = Callable[[str], None]  # (user_id) -> None, sync, best-effort


@dataclass
class ToolPermissionRow:
    tool_name: str
    effect: str


@dataclass
class SkillPermissionRow:
    skill_name: str
    enabled: bool


def add_tool_permission(
    factory: sessionmaker[Session],
    user_id: str,
    tool_name: str,
    effect: str,
    *,
    publish_invalidate: InvalidatePublisher | None = None,
) -> None:
    if effect not in {"allow", "deny"}:
        raise ValueError(f"invalid effect: {effect!r}")
    with session_scope(factory) as s:
        if s.get(User, user_id) is None:
            raise KeyError(user_id)
        existing = s.get(ToolPermission, (user_id, tool_name))
        if existing is None:
            s.add(ToolPermission(user_id=user_id, tool_name=tool_name, effect=effect))
        else:
            existing.effect = effect
    if publish_invalidate is not None:
        publish_invalidate(user_id)


def remove_tool_permission(
    factory: sessionmaker[Session],
    user_id: str,
    tool_name: str,
    *,
    publish_invalidate: InvalidatePublisher | None = None,
) -> bool:
    with session_scope(factory) as s:
        row = s.get(ToolPermission, (user_id, tool_name))
        if row is None:
            return False
        s.delete(row)
    if publish_invalidate is not None:
        publish_invalidate(user_id)
    return True


def list_tool_permissions(
    factory: sessionmaker[Session],
    user_id: str,
) -> list[ToolPermissionRow]:
    with session_scope(factory) as s:
        rows = (
            s.query(ToolPermission)
            .filter(ToolPermission.user_id == user_id)
            .order_by(ToolPermission.tool_name)
            .all()
        )
        return [ToolPermissionRow(r.tool_name, r.effect) for r in rows]


def set_skill_permission(
    factory: sessionmaker[Session],
    user_id: str,
    skill_name: str,
    enabled: bool,
    *,
    publish_invalidate: InvalidatePublisher | None = None,
) -> None:
    with session_scope(factory) as s:
        if s.get(User, user_id) is None:
            raise KeyError(user_id)
        row = s.get(SkillPermission, (user_id, skill_name))
        if row is None:
            s.add(SkillPermission(
                user_id=user_id, skill_name=skill_name, enabled=enabled,
            ))
        else:
            row.enabled = enabled
    if publish_invalidate is not None:
        publish_invalidate(user_id)


def list_skill_permissions(
    factory: sessionmaker[Session],
    user_id: str,
) -> list[SkillPermissionRow]:
    with session_scope(factory) as s:
        rows = (
            s.query(SkillPermission)
            .filter(SkillPermission.user_id == user_id)
            .order_by(SkillPermission.skill_name)
            .all()
        )
        return [SkillPermissionRow(r.skill_name, r.enabled) for r in rows]


def list_identities(
    factory: sessionmaker[Session], user_id: str,
) -> list[tuple[str, str]]:
    with session_scope(factory) as s:
        rows = s.query(Identity).filter(Identity.user_id == user_id).all()
        return [(r.channel, r.external_id) for r in rows]


def list_sessions(
    factory: sessionmaker[Session],
    user_id: str,
) -> list[dict[str, Any]]:
    with session_scope(factory) as s:
        rows = (
            s.query(SessionIndex)
            .filter(SessionIndex.user_id == user_id)
            .order_by(SessionIndex.last_active.desc())
            .all()
        )
        return [
            {
                "session_key": r.session_key,
                "channel": r.channel,
                "title": r.title,
                "status": r.status,
                "created_at": r.created_at.isoformat(),
                "last_active": r.last_active.isoformat(),
            }
            for r in rows
        ]


def close_session(
    factory: sessionmaker[Session],
    session_key: str,
) -> bool:
    """Flip session_index row status to ``archived``. The on-disk JSON
    file is the source of truth; use the per-user :class:`SessionStore`
    if you want to archive at that layer too."""
    with session_scope(factory) as s:
        row = s.get(SessionIndex, session_key)
        if row is None:
            return False
        row.status = "archived"
        return True
