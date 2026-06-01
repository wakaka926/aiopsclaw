"""In-process asyncio.Queue bus — single-worker / test mode.

Implements the same interface as RedisBus so ConsumerGroup and gateway
code work without modification. Consumer groups and ACKs are no-ops;
dead-lettered envelopes are logged and discarded.
"""

from __future__ import annotations

import asyncio

from loguru import logger

from sagentclaw.bus.envelope import Envelope
from sagentclaw.bus.redis_bus import DeliveredMessage


class AsyncioBus:
    def __init__(self) -> None:
        self._queues: dict[str, asyncio.Queue[Envelope]] = {}

    def _queue(self, stream: str) -> asyncio.Queue[Envelope]:
        if stream not in self._queues:
            self._queues[stream] = asyncio.Queue()
        return self._queues[stream]

    async def publish(
        self,
        stream: str,
        envelope: Envelope,
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        await self._queue(stream).put(envelope)
        return envelope.id

    async def ensure_group(self, stream: str, group: str) -> None:
        # No-op: asyncio queues have no consumer-group concept.
        self._queue(stream)  # ensure queue exists

    async def read(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        count: int = 16,
        block_ms: int = 1000,
    ) -> list[DeliveredMessage]:
        q = self._queue(stream)
        results: list[DeliveredMessage] = []
        timeout = block_ms / 1000.0
        try:
            envelope = await asyncio.wait_for(q.get(), timeout=timeout)
            results.append(DeliveredMessage(stream=stream, stream_id=envelope.id, envelope=envelope))
        except asyncio.TimeoutError:
            return []
        # Drain any additional messages up to count without blocking.
        while len(results) < count:
            try:
                envelope = q.get_nowait()
                results.append(DeliveredMessage(stream=stream, stream_id=envelope.id, envelope=envelope))
            except asyncio.QueueEmpty:
                break
        return results

    async def ack(self, stream: str, group: str, stream_id: str) -> None:
        pass  # No-op: asyncio.Queue has no pending-list.

    async def claim_pending(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        min_idle_ms: int,
        count: int = 32,
    ) -> list[DeliveredMessage]:
        return []  # No-op: no persistence, no pending entries.

    async def pending_count(self, stream: str, group: str) -> int:
        return self._queue(stream).qsize()

    async def send_to_dead(self, envelope: Envelope, *, reason: str) -> str:
        logger.error(
            "dead-lettered envelope id={} session_key={} reason={}",
            envelope.id,
            envelope.session_key,
            reason,
        )
        return envelope.id

    async def close(self) -> None:
        self._queues.clear()
