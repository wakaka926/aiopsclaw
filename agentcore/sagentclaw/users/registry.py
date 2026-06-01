"""User record CRUD.

This is the thin persistence layer. It deliberately knows nothing about
identities, permissions, or sessions — those live in sibling modules and
compose on top of this one. Everything here is synchronous; async callers
wrap via :func:`sagentclaw.users.db.run_in_thread`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session, sessionmaker

from sagentclaw.users.db import session_scope
from sagentclaw.users.models import User


@dataclass(frozen=True)
class UserRecord:
    user_id: str
    display_name: str | None
    status: str
    is_admin: bool
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, user: User) -> "UserRecord":
        return cls(
            user_id=user.user_id,
            display_name=user.display_name,
            status=user.status,
            is_admin=user.is_admin,
            created_at=user.created_at,
            updated_at=user.updated_at,
        )


class UserRegistry:
    """CRUD over the ``users`` table.

    Callers pass a :class:`sessionmaker`; each public method opens its own
    session_scope so individual operations commit independently. For
    multi-step writes, drop down to ``session_scope(factory)`` yourself.
    """

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

    def get(self, user_id: str) -> UserRecord | None:
        with session_scope(self._factory) as s:
            user = s.get(User, user_id)
            return UserRecord.from_model(user) if user else None

    def get_or_create(self, user_id: str, *, display_name: str | None = None) -> UserRecord:
        """Return the existing row or create one with ``status=active``.

        ``display_name`` is applied only on creation. To update later, call
        :meth:`set_display_name`.
        """
        with session_scope(self._factory) as s:
            user = s.get(User, user_id)
            if user is None:
                user = User(user_id=user_id, display_name=display_name, status="active")
                s.add(user)
                s.flush()
            return UserRecord.from_model(user)

    def set_status(self, user_id: str, status: str) -> UserRecord:
        if status not in {"active", "disabled"}:
            raise ValueError(f"invalid status: {status!r}")
        with session_scope(self._factory) as s:
            user = s.get(User, user_id)
            if user is None:
                raise KeyError(user_id)
            user.status = status
            s.flush()
            return UserRecord.from_model(user)

    def set_display_name(self, user_id: str, display_name: str | None) -> UserRecord:
        with session_scope(self._factory) as s:
            user = s.get(User, user_id)
            if user is None:
                raise KeyError(user_id)
            user.display_name = display_name
            s.flush()
            return UserRecord.from_model(user)

    def set_admin(self, user_id: str, is_admin: bool) -> UserRecord:
        with session_scope(self._factory) as s:
            user = s.get(User, user_id)
            if user is None:
                raise KeyError(user_id)
            user.is_admin = is_admin
            s.flush()
            return UserRecord.from_model(user)

    def list_users(self, *, status: str | None = None) -> list[UserRecord]:
        with session_scope(self._factory) as s:
            q = s.query(User)
            if status is not None:
                q = q.filter(User.status == status)
            return [UserRecord.from_model(u) for u in q.order_by(User.created_at).all()]
