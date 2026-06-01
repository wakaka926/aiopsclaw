"""Tests for the RedisBus wrapper. Runs against fakeredis."""

from __future__ import annotations

import pytest
from fakeredis import aioredis as fakeredis

from sagentclaw.bus.envelope import Envelope
from sagentclaw.bus.redis_bus import (
    STREAM_DEAD,
    STREAM_INBOUND,
    RedisBus,
    group_inbound,
    stream_outbound,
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
        payload={"text": "hi"},
    )


async def test_publish_and_consume_one_message(bus) -> None:
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    await bus.publish(STREAM_INBOUND, _env())

    delivered = await bus.read(STREAM_INBOUND, group_inbound(), "worker-1")
    assert len(delivered) == 1
    msg = delivered[0]
    assert msg.envelope.session_key == "web:u_1:s_1"
    assert msg.envelope.payload == {"text": "hi"}

    await bus.ack(msg.stream, group_inbound(), msg.stream_id)
    assert await bus.pending_count(STREAM_INBOUND, group_inbound()) == 0


async def test_unacked_message_stays_pending(bus) -> None:
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    await bus.publish(STREAM_INBOUND, _env())
    await bus.read(STREAM_INBOUND, group_inbound(), "worker-1")
    assert await bus.pending_count(STREAM_INBOUND, group_inbound()) == 1


async def test_claim_pending_transfers_to_new_consumer(bus) -> None:
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    await bus.publish(STREAM_INBOUND, _env())

    # consumer A reads but never acks — simulates a crash
    read_a = await bus.read(STREAM_INBOUND, group_inbound(), "worker-A", block_ms=50)
    assert len(read_a) == 1

    # consumer B claims everything idle > 0ms
    claimed = await bus.claim_pending(
        STREAM_INBOUND,
        group_inbound(),
        "worker-B",
        min_idle_ms=0,
    )
    assert len(claimed) == 1
    assert claimed[0].envelope.id == read_a[0].envelope.id

    await bus.ack(claimed[0].stream, group_inbound(), claimed[0].stream_id)
    assert await bus.pending_count(STREAM_INBOUND, group_inbound()) == 0


async def test_read_is_non_blocking_when_empty(bus) -> None:
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    delivered = await bus.read(
        STREAM_INBOUND, group_inbound(), "worker-1", block_ms=10
    )
    assert delivered == []


async def test_outbound_stream_per_channel(bus) -> None:
    stream = stream_outbound("web")
    await bus.publish(stream, _env(), maxlen=10)
    await bus.ensure_group(stream, "sagentclaw-out-web")
    delivered = await bus.read(stream, "sagentclaw-out-web", "channel-1")
    assert len(delivered) == 1
    assert delivered[0].envelope.channel == "web"


async def test_send_to_dead_copies_envelope(bus) -> None:
    env = _env()
    await bus.send_to_dead(env, reason="retry_limit_exceeded")

    await bus.ensure_group(STREAM_DEAD, "dead-inspector")
    delivered = await bus.read(STREAM_DEAD, "dead-inspector", "inspector-1")
    assert len(delivered) == 1
    # __dead_reason is extra and ignored by Envelope.from_redis_fields
    assert delivered[0].envelope.id == env.id


async def test_ensure_group_is_idempotent(bus) -> None:
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    # second call must not raise
    await bus.ensure_group(STREAM_INBOUND, group_inbound())


async def test_maxlen_caps_stream_size(bus) -> None:
    stream = stream_outbound("web")
    await bus.publish(stream, _env(), maxlen=2, approximate=False)
    await bus.publish(stream, _env(), maxlen=2, approximate=False)
    await bus.publish(stream, _env(), maxlen=2, approximate=False)
    length = await bus._client.xlen(stream)
    assert length == 2
