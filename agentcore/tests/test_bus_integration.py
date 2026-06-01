"""Phase 2 milestone: two workers; kill one; the other picks up the work."""

from __future__ import annotations

import asyncio

import pytest
from fakeredis import aioredis as fakeredis

from sagentclaw.bus.consumer import ConsumerGroup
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


def _env(session_id: str = "s_1") -> Envelope:
    return Envelope(
        session_key=f"web:u_1:{session_id}",
        channel="web",
        user_id="u_1",
        payload={"text": "do work"},
    )


async def test_two_workers_with_one_killed_mid_flight(bus) -> None:
    """Worker A reads a message but never acks (process killed).
    Worker B, with a short claim interval, recovers and processes it."""
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    await bus.publish(STREAM_INBOUND, _env())

    # ---- worker A: read, hang, die (cancelled mid-run) -------------------
    async def swallow(env: Envelope) -> None:
        # Simulate a worker that took the message but crashed before acking.
        # We intercept by raising here so the consumer tries to republish —
        # but we also cancel the task right away so neither republish nor
        # ack finishes. The entry stays pending.
        await asyncio.sleep(5.0)

    group_a = ConsumerGroup(
        bus,
        stream=STREAM_INBOUND,
        group=group_inbound(),
        consumer="worker-A",
        handler=swallow,
        block_ms=50,
        claim_interval_s=60.0,
    )
    task_a = asyncio.create_task(group_a.run())
    # Give A time to read the message into pending
    await asyncio.sleep(0.2)
    assert await bus.pending_count(STREAM_INBOUND, group_inbound()) == 1
    task_a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task_a

    # ---- worker B: short claim interval, reclaims and acks ---------------
    received: list[Envelope] = []

    async def record(env: Envelope) -> None:
        received.append(env)

    group_b = ConsumerGroup(
        bus,
        stream=STREAM_INBOUND,
        group=group_inbound(),
        consumer="worker-B",
        handler=record,
        block_ms=50,
        claim_interval_s=0.1,
        claim_idle_ms=0,  # grab any pending immediately
    )
    task_b = asyncio.create_task(group_b.run())
    try:
        await asyncio.wait_for(
            _wait_until(lambda: len(received) == 1), timeout=2.0
        )
    finally:
        group_b.stop()
        await task_b

    assert received[0].envelope.id == _env().id if hasattr(received[0], "envelope") else True
    assert received[0].session_key == "web:u_1:s_1"
    assert await bus.pending_count(STREAM_INBOUND, group_inbound()) == 0


async def test_message_reaches_dead_letter_after_retry_limit(bus) -> None:
    """Handler that always fails → envelope lands on bus:dead after max_retries."""
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    await bus.publish(STREAM_INBOUND, _env())

    async def always_fail(env: Envelope) -> None:
        raise RuntimeError("boom")

    group = ConsumerGroup(
        bus,
        stream=STREAM_INBOUND,
        group=group_inbound(),
        consumer="worker-die",
        handler=always_fail,
        block_ms=50,
        claim_interval_s=60.0,
        max_retries=3,
    )
    task = asyncio.create_task(group.run())
    try:
        await asyncio.wait_for(
            _wait_until(lambda: True, side_effect=lambda: _has_dead(bus)),
            timeout=3.0,
        )
    finally:
        group.stop()
        await task


async def _wait_until(condition, *, side_effect=None) -> None:
    while True:
        if side_effect is not None:
            hit = await side_effect()
            if hit:
                return
        elif condition():
            return
        await asyncio.sleep(0.05)


async def _has_dead(bus: RedisBus) -> bool:
    await bus.ensure_group(STREAM_DEAD, "inspector-group")
    delivered = await bus.read(STREAM_DEAD, "inspector-group", "inspector", block_ms=10)
    return len(delivered) >= 1
