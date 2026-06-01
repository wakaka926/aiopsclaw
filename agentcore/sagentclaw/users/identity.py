"""Identity resolution and binding.

Maps ``(channel, external_id)`` pairs to internal ``user_id`` values.
Responsibilities:

- Look up existing bindings (fast path)
- Auto-register new users when enabled (slow path; guarded by a UNIQUE
  constraint so concurrent inbound messages converge on a single user_id)
- Gate disabled users: resolving an identity whose target user has
  ``status != active`` raises :class:`UserDisabled` so the gateway can
  reject the message uniformly
- Bind / unbind mappings explicitly (admin operations). Per plan 1.0 we
  do not retain history — unbind is a hard DELETE, rebind is DELETE+INSERT.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from sagentclaw.users.db import session_scope
from sagentclaw.users.errors import UnknownIdentity, UserDisabled
from sagentclaw.users.models import Identity, User
from sagentclaw.users.registry import UserRegistry


def _default_user_id_factory() -> str:
    return f"u_{secrets.token_hex(6)}"


class IdentityResolver:
    """Resolve inbound identities to internal user IDs."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        registry: UserRegistry,
        *,
        auto_register: bool = True,
        user_id_factory: Callable[[], str] = _default_user_id_factory,
    ) -> None:
        self._factory = session_factory
        self._registry = registry
        self._auto_register = auto_register
        self._make_user_id = user_id_factory

    def resolve(
        self,
        channel: str,
        external_id: str,
        *,
        display_name: str | None = None,
    ) -> str:
        """Return the user_id bound to ``(channel, external_id)``.

        Raises:
            UserDisabled: the bound user exists but is not active
            UnknownIdentity: no binding exists and ``auto_register`` is false
        """
        user_id = self._lookup(channel, external_id)
        if user_id is not None:
            self._ensure_active(user_id)
            return user_id

        if not self._auto_register:
            raise UnknownIdentity(channel, external_id)

        return self._auto_register_user(channel, external_id, display_name)

    def bind(self, user_id: str, channel: str, external_id: str) -> None:
        """Attach an identity to a user. Replaces any existing binding
        for the same (channel, external_id)."""
        with session_scope(self._factory) as s:
            if s.get(User, user_id) is None:
                raise KeyError(user_id)
            existing = s.get(Identity, (channel, external_id))
            if existing is not None:
                s.delete(existing)
                s.flush()
            s.add(Identity(channel=channel, external_id=external_id, user_id=user_id))

    def unbind(self, channel: str, external_id: str) -> bool:
        """Remove a binding. Returns True if a row was deleted."""
        with session_scope(self._factory) as s:
            row = s.get(Identity, (channel, external_id))
            if row is None:
                return False
            s.delete(row)
            return True

    def list_for_user(self, user_id: str) -> list[tuple[str, str]]:
        with session_scope(self._factory) as s:
            rows = s.query(Identity).filter(Identity.user_id == user_id).all()
            return [(r.channel, r.external_id) for r in rows]

    def _lookup(self, channel: str, external_id: str) -> str | None:
        with session_scope(self._factory) as s:
            row = s.get(Identity, (channel, external_id))
            return row.user_id if row else None

    def _ensure_active(self, user_id: str) -> None:
        record = self._registry.get(user_id)
        if record is None or record.status != "active":
            raise UserDisabled(user_id)

    def _auto_register_user(
        self,
        channel: str,
        external_id: str,
        display_name: str | None,
    ) -> str:
        """Allocate a user_id and bind the identity atomically.

        The identity UNIQUE constraint is the concurrency-safe rendezvous
        point: if two inbound messages race, one wins the insert and the
        other gets an IntegrityError, after which it re-reads the binding
        and converges on the winner's user_id.
        """
        new_user_id = self._make_user_id()
        try:
            with session_scope(self._factory) as s:
                s.add(User(user_id=new_user_id, display_name=display_name, status="active"))
                s.flush()
                s.add(
                    Identity(
                        channel=channel,
                        external_id=external_id,
                        user_id=new_user_id,
                    )
                )
        except IntegrityError:
            existing = self._lookup(channel, external_id)
            if existing is None:
                raise
            self._ensure_active(existing)
            return existing
        return new_user_id
