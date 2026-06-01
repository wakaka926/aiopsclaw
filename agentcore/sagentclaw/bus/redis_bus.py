"""Async Redis Streams wrapper — the rendezvous point for all bus traffic.

Responsibilities:

- Publish envelopes to named streams (``publish``) with optional MAXLEN
- Consume via Redis consumer groups (``read`` / ``ack``)
- Reclaim pending work from crashed consumers (``claim_pending``)

Conventions (docs/实施计划.md Phase 2):

    bus:inbound                 — sharded by hash(session_key) % N
    bus:outbound:{channel}      — one group per channel
    bus:control                 — cancel / invalidation / broadcast
    bus:tool-progress           — ephemeral progress (MAXLEN ~ 1000)
    bus:dead                    — dead-letter after max retries
    bus:control:invalidate      — permission cache invalidation

Consumer group names follow ``sagentclaw-inbound`` /
``sagentclaw-out-{channel}``; consumer names must embed ``hostname+pid``
so restarts don't collide with the previous instance's pending list.
"""

from __future__ import annotations

from dataclasses import dataclass

from loguru import logger
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from sagentclaw.bus.envelope import Envelope

# Stream names
STREAM_INBOUND = "bus:inbound"
STREAM_CONTROL = "bus:control"
STREAM_TOOL_PROGRESS = "bus:tool-progress"
STREAM_DEAD = "bus:dead"
STREAM_CONTROL_INVALIDATE = "bus:control:invalidate"

# Upper bound on tool-progress retention — informational only, not durable
TOOL_PROGRESS_MAXLEN = 1000


def stream_outbound(channel: str) -> str:
    return f"bus:outbound:{channel}"


def group_inbound() -> str:
    return "sagentclaw-inbound"


def group_outbound(channel: str) -> str:
    return f"sagentclaw-out-{channel}"


@dataclass
class DeliveredMessage:
    """One entry pulled from a consumer group. ``stream_id`` is the Redis
    stream-entry id (e.g. ``1700000000000-0``) used for ACK / XPENDING.
    """

    stream: str
    stream_id: str
    envelope: Envelope


class RedisBus:
    def __init__(self, client: Redis) -> None:
        self._client = client

    @classmethod
    def from_url(cls, url: str) -> "RedisBus":
        # ``decode_responses=True`` lets callers work in str rather than
        # bytes; envelope values are already plain JSON-strings.
        return cls(Redis.from_url(url, decode_responses=True))

    async def close(self) -> None:
        await self._client.aclose()

    # -----------------------------
    # Publish
    # -----------------------------

    async def publish(
        self,
        stream: str,
        envelope: Envelope,
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        """XADD an envelope. Returns the assigned stream entry id.

        ``maxlen`` trims the stream to at most that many entries. Use
        it for ephemeral streams (tool-progress) where unbounded growth
        would be unsafe; leave it None for durable streams like
        bus:inbound.
        """
        return await self._client.xadd(
            stream,
            envelope.to_redis_fields(),
            maxlen=maxlen,
            approximate=approximate,
        )

    # -----------------------------
    # Consumer groups
    # -----------------------------

    async def ensure_group(self, stream: str, group: str) -> None:
        """Create the consumer group if it does not exist.

        The MKSTREAM flag creates the stream lazily so callers don't
        have to seed it first. Calling this on an existing group is a
        no-op (BUSYGROUP is swallowed).
        """
        try:
            await self._client.xgroup_create(stream, group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def read(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        count: int = 16,
        block_ms: int = 1000,
    ) -> list[DeliveredMessage]:
        """Read new messages for this consumer (``>`` cursor).

        Returns an empty list on block timeout. The caller is
        responsible for calling :meth:`ack` after successful processing.
        """
        response = await self._client.xreadgroup(
            group,
            consumer,
            streams={stream: ">"},
            count=count,
            block=block_ms,
        )
        return _parse_stream_response(response)

    async def ack(self, stream: str, group: str, stream_id: str) -> None:
        await self._client.xack(stream, group, stream_id)

    async def claim_pending(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        min_idle_ms: int,
        count: int = 32,
    ) -> list[DeliveredMessage]:
        """Reclaim entries whose previous consumer has been idle too long.

        XAUTOCLAIM is the right primitive here — it atomically scans
        pending entries and transfers ownership to ``consumer``. Use this
        on startup to recover from the previous process crashing, and
        periodically in steady state as a safety net.
        """
        response = await self._client.xautoclaim(
            name=stream,
            groupname=group,
            consumername=consumer,
            min_idle_time=min_idle_ms,
            start_id="0-0",
            count=count,
        )
        # redis-py returns (next_cursor, claimed_entries[, deleted_ids])
        entries = response[1] if len(response) >= 2 else []
        return _parse_claimed_entries(stream, entries)

    async def pending_count(self, stream: str, group: str) -> int:
        summary = await self._client.xpending(stream, group)
        return int(summary["pending"]) if summary else 0

    # -----------------------------
    # Dead-letter
    # -----------------------------

    async def send_to_dead(
        self,
        envelope: Envelope,
        *,
        reason: str,
    ) -> str:
        """Copy an envelope onto bus:dead and tag it with the failure reason.

        The original envelope fields are preserved so operators can
        requeue it after fixing the underlying bug.
        """
        fields = envelope.to_redis_fields()
        fields["__dead_reason"] = reason
        stream_id = await self._client.xadd(STREAM_DEAD, fields)
        logger.error(
            "dead-lettered envelope id={} session_key={} reason={}",
            envelope.id,
            envelope.session_key,
            reason,
        )
        return stream_id


def _parse_stream_response(
    response: list[tuple[str, list[tuple[str, dict[str, str]]]]],
) -> list[DeliveredMessage]:
    out: list[DeliveredMessage] = []
    for stream, entries in response:
        for stream_id, fields in entries:
            try:
                env = Envelope.from_redis_fields(fields)
            except (KeyError, ValueError) as exc:
                logger.warning(
                    "malformed envelope on {} ({}): {}", stream, stream_id, exc
                )
                continue
            out.append(DeliveredMessage(stream=stream, stream_id=stream_id, envelope=env))
    return out


def _parse_claimed_entries(
    stream: str,
    entries: list[tuple[str, dict[str, str]]],
) -> list[DeliveredMessage]:
    out: list[DeliveredMessage] = []
    for stream_id, fields in entries:
        if not fields:
            # Entry was deleted — XAUTOCLAIM returns stubs for those.
            continue
        try:
            env = Envelope.from_redis_fields(fields)
        except (KeyError, ValueError) as exc:
            logger.warning("malformed claimed envelope on {} ({}): {}", stream, stream_id, exc)
            continue
        out.append(DeliveredMessage(stream=stream, stream_id=stream_id, envelope=env))
    return out
