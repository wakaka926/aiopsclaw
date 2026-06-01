"""Smoke test for the async facades."""

from __future__ import annotations

from pathlib import Path

import pytest

from sagentclaw.session.store import SessionRecord, SessionStore
from sagentclaw.users.asyncio import (
    AsyncIdentityResolver,
    AsyncSessionStore,
    AsyncUserRegistry,
)
from sagentclaw.users.db import create_users_engine, make_session_factory
from sagentclaw.users.identity import IdentityResolver
from sagentclaw.users.registry import UserRegistry
from sagentclaw.workspace.resolver import WorkspaceResolver


@pytest.mark.asyncio
async def test_async_facades_round_trip(tmp_path: Path) -> None:
    engine = create_users_engine(tmp_path / "registry.db")
    factory = make_session_factory(engine)
    reg = AsyncUserRegistry(UserRegistry(factory))
    ident = AsyncIdentityResolver(IdentityResolver(factory, UserRegistry(factory)))

    # registry round trip
    created = await reg.get_or_create("u_async", display_name="Al")
    assert created.display_name == "Al"
    assert (await reg.get("u_async")).user_id == "u_async"

    # identity auto-register
    uid = await ident.resolve("web", "alice")
    assert uid.startswith("u_")
    assert await ident.resolve("web", "alice") == uid  # stable

    # session store
    ws = WorkspaceResolver(tmp_path / "ws").resolve("web", uid)
    store = AsyncSessionStore(
        SessionStore(ws, channel="web", user_id=uid, session_factory=factory)
    )
    record = SessionRecord(session_id="s1", user_id=uid, channel="web")
    await store.save(record)
    assert (await store.load("s1")).session_id == "s1"
    assert await store.list_ids() == ["s1"]
    assert await store.archive("s1") is True
    assert await store.delete("s1") is True
    assert await store.load("s1") is None
