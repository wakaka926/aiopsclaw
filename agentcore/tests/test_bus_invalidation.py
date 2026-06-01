"""Tests for RedisInvalidationBus end-to-end with PermissionPolicy."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fakeredis import aioredis as fakeredis

from sagentclaw.bus.invalidation import RedisInvalidationBus
from sagentclaw.users.db import create_users_engine, make_session_factory, session_scope
from sagentclaw.users.models import ToolPermission, User
from sagentclaw.users.permissions import PermissionPolicy


async def _wait(condition, *, timeout: float = 1.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition never became true")


async def test_subscriber_receives_published_user_id() -> None:
    client = fakeredis.FakeRedis(decode_responses=True)
    bus = RedisInvalidationBus(client)
    received: list[str] = []
    bus.subscribe(received.append)

    await bus.start()
    try:
        await bus.publish("u_1")
        await _wait(lambda: received == ["u_1"])
    finally:
        await bus.stop()
        await client.aclose()


async def test_permission_policy_invalidates_on_event(tmp_path: Path) -> None:
    engine = create_users_engine(tmp_path / "registry.db")
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        s.add(User(user_id="u_1"))

    client = fakeredis.FakeRedis(decode_responses=True)
    bus = RedisInvalidationBus(client)
    policy = PermissionPolicy(factory, cache_ttl=60.0, invalidation_bus=bus)

    await bus.start()
    try:
        # prime the cache
        assert policy.can_use_tool("u_1", "shell") is True
        # add a deny row directly — cache hides it until invalidation
        with session_scope(factory) as s:
            s.add(ToolPermission(user_id="u_1", tool_name="shell", effect="deny"))
        assert policy.can_use_tool("u_1", "shell") is True

        await bus.publish("u_1")
        await _wait(lambda: policy.can_use_tool("u_1", "shell") is False)
    finally:
        await bus.stop()
        await client.aclose()


async def test_start_and_stop_are_idempotent() -> None:
    client = fakeredis.FakeRedis(decode_responses=True)
    bus = RedisInvalidationBus(client)
    try:
        await bus.start()
        await bus.start()  # no-op
        await bus.stop()
        await bus.stop()  # no-op
    finally:
        await client.aclose()


async def test_only_new_events_are_delivered() -> None:
    """Publications before start() must not fire — we subscribe from $."""
    client = fakeredis.FakeRedis(decode_responses=True)
    bus = RedisInvalidationBus(client)
    received: list[str] = []
    bus.subscribe(received.append)

    await client.xadd("bus:control:invalidate", {"user_id": "u_old"})
    await bus.start()
    try:
        await asyncio.sleep(0.1)
        assert received == []

        await bus.publish("u_new")
        await _wait(lambda: received == ["u_new"])
    finally:
        await bus.stop()
        await client.aclose()
