"""Async facades around the synchronous users / session layer.

Phase 1.0 decided the DB layer stays synchronous. Callers living on the
asyncio event loop (agent loop, channel adapters, gateway) should use the
facades in this module to avoid blocking the loop on DB / filesystem I/O.

Each facade is a thin wrapper: it holds a reference to the sync object
and dispatches every call through :func:`run_in_thread`. No caching,
no retries — those belong upstream.
"""

from __future__ import annotations

from pathlib import Path

from sagentclaw.session.store import SessionRecord, SessionStore, rebuild_index
from sagentclaw.users.db import run_in_thread
from sagentclaw.users.identity import IdentityResolver
from sagentclaw.users.registry import UserRecord, UserRegistry


class AsyncUserRegistry:
    def __init__(self, inner: UserRegistry) -> None:
        self._inner = inner

    async def get(self, user_id: str) -> UserRecord | None:
        return await run_in_thread(self._inner.get, user_id)

    async def get_or_create(
        self, user_id: str, *, display_name: str | None = None
    ) -> UserRecord:
        return await run_in_thread(
            self._inner.get_or_create, user_id, display_name=display_name
        )

    async def set_status(self, user_id: str, status: str) -> UserRecord:
        return await run_in_thread(self._inner.set_status, user_id, status)

    async def set_display_name(
        self, user_id: str, display_name: str | None
    ) -> UserRecord:
        return await run_in_thread(
            self._inner.set_display_name, user_id, display_name
        )

    async def list_users(self, *, status: str | None = None) -> list[UserRecord]:
        return await run_in_thread(self._inner.list_users, status=status)


class AsyncIdentityResolver:
    def __init__(self, inner: IdentityResolver) -> None:
        self._inner = inner

    async def resolve(
        self,
        channel: str,
        external_id: str,
        *,
        display_name: str | None = None,
    ) -> str:
        return await run_in_thread(
            self._inner.resolve, channel, external_id, display_name=display_name
        )

    async def bind(self, user_id: str, channel: str, external_id: str) -> None:
        await run_in_thread(self._inner.bind, user_id, channel, external_id)

    async def unbind(self, channel: str, external_id: str) -> bool:
        return await run_in_thread(self._inner.unbind, channel, external_id)

    async def list_for_user(self, user_id: str) -> list[tuple[str, str]]:
        return await run_in_thread(self._inner.list_for_user, user_id)


class AsyncSessionStore:
    def __init__(self, inner: SessionStore) -> None:
        self._inner = inner

    async def load(self, session_id: str) -> SessionRecord | None:
        return await run_in_thread(self._inner.load, session_id)

    async def save(self, record: SessionRecord) -> None:
        await run_in_thread(self._inner.save, record)

    async def delete(self, session_id: str) -> bool:
        return await run_in_thread(self._inner.delete, session_id)

    async def archive(self, session_id: str) -> bool:
        return await run_in_thread(self._inner.archive, session_id)

    async def list_ids(self) -> list[str]:
        return await run_in_thread(self._inner.list_ids)


async def rebuild_index_async(
    workspace_root: Path,
    session_factory,  # type: ignore[no-untyped-def]
) -> int:
    return await run_in_thread(rebuild_index, workspace_root, session_factory)
