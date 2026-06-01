"""Phase 6 worker tests: lanes + sharding + end-to-end dispatch."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fakeredis import aioredis as fakeredis

from sagentclaw.bus.envelope import Envelope
from sagentclaw.bus.redis_bus import (
    STREAM_INBOUND,
    RedisBus,
    group_inbound,
    stream_outbound,
)
from sagentclaw.cli.gateway import build_gateway_deps as build_worker
from sagentclaw.cli.gateway import shard_for
from sagentclaw.config.schema import Settings
from sagentclaw.providers import MockProvider, ScriptedTurn
from sagentclaw.session.lanes import SessionLanes
from sagentclaw.workspace.resolver import make_session_key

# -------------------------------------------------------------------- sharding


def test_shard_is_stable_and_evenly_distributed() -> None:
    counts = [0, 0, 0, 0]
    for i in range(1000):
        key = f"web:u_{i}:s_{i}"
        counts[shard_for(key, 4)] += 1
    # Rough sanity: each bucket lands in the 15%–35% range.
    for c in counts:
        assert 150 <= c <= 350, counts


def test_same_key_routes_to_same_shard() -> None:
    key = "web:u_test:s_1"
    assert shard_for(key, 4) == shard_for(key, 4)


# -------------------------------------------------------------------- lanes


async def test_lanes_serialize_same_session() -> None:
    order: list[str] = []
    tick = asyncio.Event()

    async def handler(envelope: Envelope) -> None:
        order.append(envelope.id)
        # Let the test enqueue the next message before this one finishes
        # — the lane must still serialize them.
        await asyncio.sleep(0.05)
        order.append(f"done:{envelope.id}")
        tick.set()

    lanes = SessionLanes(handler)
    session_key = "web:u_a:s_1"
    await lanes.submit(Envelope(session_key=session_key, channel="web",
                                user_id="u_a", payload={}, id="e1"))
    await lanes.submit(Envelope(session_key=session_key, channel="web",
                                user_id="u_a", payload={}, id="e2"))
    await asyncio.sleep(0.2)
    await lanes.drain_and_close()
    assert order == ["e1", "done:e1", "e2", "done:e2"]


async def test_lanes_concurrent_across_sessions() -> None:
    start_count = 0
    peak = 0
    in_flight = 0
    lock = asyncio.Lock()

    async def handler(envelope: Envelope) -> None:
        nonlocal start_count, peak, in_flight
        async with lock:
            start_count += 1
            in_flight += 1
            peak = max(peak, in_flight)
        await asyncio.sleep(0.05)
        async with lock:
            in_flight -= 1

    lanes = SessionLanes(handler)
    for i in range(4):
        await lanes.submit(Envelope(
            session_key=f"web:u_{i}:s_1",
            channel="web", user_id=f"u_{i}", payload={}, id=f"e{i}",
        ))
    await asyncio.sleep(0.2)
    await lanes.drain_and_close()
    assert peak >= 2, "different sessions must be able to run concurrently"


async def test_lanes_sweep_idle_removes_stale() -> None:
    async def handler(envelope: Envelope) -> None:
        return None

    lanes = SessionLanes(handler, idle_ttl_s=0.05)
    await lanes.submit(Envelope(
        session_key="web:u:s", channel="web", user_id="u", payload={},
    ))
    await asyncio.sleep(0.2)
    reaped = await lanes.sweep_idle()
    assert reaped == 1
    assert lanes.active_lane_count() == 0
    await lanes.drain_and_close()


# -------------------------------------------------------------------- worker end-to-end


@pytest.fixture
async def redis_client():
    client = fakeredis.FakeRedis(decode_responses=True)
    yield client
    await client.aclose()


def _make_settings(tmp_path: Path, *, instance_id: int = 0, instance_count: int = 1) -> Settings:
    return Settings(
        redis_url="redis://localhost:6379/0",
        workspace_root=tmp_path / "ws",
        users_db_path=tmp_path / "_users" / "registry.db",
        default_provider="mock",
        default_model="mock-test",
        instance_id=instance_id,
        instance_count=instance_count,
    )


async def test_worker_processes_inbound_envelope(tmp_path, redis_client) -> None:
    settings = _make_settings(tmp_path)
    provider = MockProvider([ScriptedTurn(content="echo: hello")])
    worker = build_worker(settings, provider, redis_client=redis_client)

    # Publish an inbound envelope directly.
    bus = RedisBus(redis_client)
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    user_id = "u_alice"
    # gateway-level resolution would normally set the user_id; here we
    # short-circuit because we're testing the worker loop, not channels.
    from sagentclaw.users.db import create_users_engine, make_session_factory
    from sagentclaw.users.registry import UserRegistry
    engine = create_users_engine(settings.users_db_path)
    factory = make_session_factory(engine)
    UserRegistry(factory).get_or_create(user_id)

    envelope = Envelope(
        session_key=make_session_key("web", user_id, "s_1"),
        channel="web",
        user_id=user_id,
        payload={"text": "hello"},
    )
    await bus.publish(STREAM_INBOUND, envelope)

    run_task = asyncio.create_task(worker.run())
    try:
        for _ in range(50):
            await asyncio.sleep(0.05)
            entries = await redis_client.xrange(stream_outbound("web"))
            if entries:
                break
        assert entries, "worker did not publish an outbound reply in time"
        _, fields = entries[0]
        payload = json.loads(fields["payload"])
        assert payload["text"] == "echo: hello"
    finally:
        await worker.stop()
        try:
            await asyncio.wait_for(run_task, timeout=5.0)
        except asyncio.TimeoutError:
            run_task.cancel()


async def test_worker_shard_mismatch_is_ignored(tmp_path, redis_client) -> None:
    settings = _make_settings(tmp_path, instance_id=0, instance_count=4)
    provider = MockProvider([])  # must not be called
    worker = build_worker(settings, provider, redis_client=redis_client)

    # Find a session_key whose shard is not 0.
    other_key = None
    for i in range(100):
        key = f"web:u_{i}:s_1"
        if shard_for(key, 4) != 0:
            other_key = key
            break
    assert other_key is not None
    bus = RedisBus(redis_client)
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    await bus.publish(STREAM_INBOUND, Envelope(
        session_key=other_key, channel="web", user_id="u_other",
        payload={"text": "nope"},
    ))

    run_task = asyncio.create_task(worker.run())
    try:
        await asyncio.sleep(0.3)
        # Outbound stream must be empty — envelope was not ours.
        entries = await redis_client.xrange(stream_outbound("web"))
        assert entries == []
        # And the inbound group must have acked it so it doesn't stick.
        pending = await bus.pending_count(STREAM_INBOUND, group_inbound())
        assert pending == 0
    finally:
        await worker.stop()
        try:
            await asyncio.wait_for(run_task, timeout=5.0)
        except asyncio.TimeoutError:
            run_task.cancel()
