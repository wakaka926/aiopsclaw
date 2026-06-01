"""Tests for ConsumerGroup: success, retry, dead-letter, crash recovery."""

from __future__ import annotations

import asyncio

import pytest
from fakeredis import aioredis as fakeredis

from sagentclaw.bus.consumer import ConsumerGroup, make_consumer_name
from sagentclaw.bus.envelope import Envelope
from sagentclaw.bus.redis_bus import (
    STREAM_DEAD,
    STREAM_INBOUND,
    RedisBus,
    group_inbound,
)


@pytest.fixture
async def bus():
    client = fakeredis.FakeRedis(decode_responses=True)
    yield RedisBus(client)
    await client.aclose()


def _env(session_id: str = "s_1", *, retry_count: int = 0) -> Envelope:
    return Envelope(
        session_key=f"web:u_1:{session_id}",
        channel="web",
        user_id="u_1",
        payload={"text": "hi"},
        retry_count=retry_count,
    )


async def _run_briefly(group: ConsumerGroup, *, seconds: float = 0.3) -> None:
    task = asyncio.create_task(group.run())
    await asyncio.sleep(seconds)
    group.stop()
    await asyncio.wait_for(task, timeout=2.0)


async def test_successful_handler_acks_message(bus) -> None:
    received: list[Envelope] = []

    async def handler(env: Envelope) -> None:
        received.append(env)

    group = ConsumerGroup(
        bus,
        stream=STREAM_INBOUND,
        group=group_inbound(),
        consumer="worker-A",
        handler=handler,
        block_ms=50,
        claim_interval_s=60.0,
    )
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    await bus.publish(STREAM_INBOUND, _env())

    await _run_briefly(group)
    assert len(received) == 1
    assert await bus.pending_count(STREAM_INBOUND, group_inbound()) == 0


async def test_failing_handler_republishes_with_bumped_retry(bus) -> None:
    attempts: list[int] = []

    async def handler(env: Envelope) -> None:
        attempts.append(env.retry_count)
        raise RuntimeError("boom")

    group = ConsumerGroup(
        bus,
        stream=STREAM_INBOUND,
        group=group_inbound(),
        consumer="worker-A",
        handler=handler,
        block_ms=50,
        claim_interval_s=60.0,
        max_retries=3,
    )
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    await bus.publish(STREAM_INBOUND, _env())

    await _run_briefly(group, seconds=0.5)

    # retry_count progression: 0 → 1 → 2, then dead-letter at 3
    assert attempts[:3] == [0, 1, 2]
    # original + 2 republishes = 3 entries total in inbound; all acked by now
    assert await bus.pending_count(STREAM_INBOUND, group_inbound()) == 0


async def test_dead_letter_after_max_retries(bus) -> None:
    async def handler(env: Envelope) -> None:
        raise RuntimeError("always fails")

    group = ConsumerGroup(
        bus,
        stream=STREAM_INBOUND,
        group=group_inbound(),
        consumer="worker-A",
        handler=handler,
        block_ms=50,
        claim_interval_s=60.0,
        max_retries=3,
    )
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    await bus.publish(STREAM_INBOUND, _env())

    await _run_briefly(group, seconds=0.5)

    await bus.ensure_group(STREAM_DEAD, "dead-inspector")
    dead = await bus.read(STREAM_DEAD, "dead-inspector", "inspector", block_ms=50)
    assert len(dead) == 1
    assert dead[0].envelope.session_key == "web:u_1:s_1"


async def test_startup_recovery_claims_pending_entries(bus) -> None:
    """Simulate a crashed worker: publish, consume, die without acking,
    then start a new consumer that should pick up the pending entry."""
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    await bus.publish(STREAM_INBOUND, _env())

    # Consumer A reads but never acks
    await bus.read(STREAM_INBOUND, group_inbound(), "worker-A-dead", block_ms=50)
    assert await bus.pending_count(STREAM_INBOUND, group_inbound()) == 1

    # Consumer B starts up and should reclaim
    received: list[Envelope] = []

    async def handler(env: Envelope) -> None:
        received.append(env)

    group_b = ConsumerGroup(
        bus,
        stream=STREAM_INBOUND,
        group=group_inbound(),
        consumer="worker-B",
        handler=handler,
        block_ms=50,
        claim_interval_s=60.0,
    )

    await _run_briefly(group_b, seconds=0.3)
    assert len(received) == 1
    assert await bus.pending_count(STREAM_INBOUND, group_inbound()) == 0


async def test_make_consumer_name_is_unique() -> None:
    names = {make_consumer_name() for _ in range(10)}
    assert len(names) == 10
    assert all(n.startswith("worker-") for n in names)
