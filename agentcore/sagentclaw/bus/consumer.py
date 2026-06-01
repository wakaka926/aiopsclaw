"""Consumer group runner.

Wraps :class:`RedisBus` with:

- a run loop that pulls envelopes, hands them to a handler, and ACKs on success
- crash recovery via ``XAUTOCLAIM`` on startup and periodically thereafter
- retry tracking: failing handlers leave entries pending until the idle
  threshold expires, at which point another consumer claims them; once
  ``retry_count`` exceeds ``max_retries`` the envelope is moved to
  ``bus:dead`` and ACKed

Per Phase 2 decisions (docs/实施计划.md 2.0): max_retries=3; dead-letter
emits a single ``log.error`` line with envelope id + exception type —
no alerting integration yet.

Consumer names follow ``{prefix}-{hostname}-{pid}-{short_id}`` so restarts
do not collide with the previous instance's pending list.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import socket
from collections.abc import Awaitable, Callable

from loguru import logger

from sagentclaw.bus.envelope import Envelope
from sagentclaw.bus.redis_bus import DeliveredMessage

# Accept any bus that implements the read/ack/claim_pending/publish/ensure_group
# interface — both RedisBus and AsyncioBus qualify.
BusProtocol = object

MessageHandler = Callable[[Envelope], Awaitable[None]]

DEFAULT_MAX_RETRIES = 3
DEFAULT_CLAIM_IDLE_MS = 30_000  # reclaim work abandoned for 30s
DEFAULT_CLAIM_INTERVAL_S = 10.0


def make_consumer_name(prefix: str = "worker") -> str:
    """Stable-per-process consumer name. Embeds hostname+pid so a
    restart gets a fresh name and can't mistake itself for its ghost."""
    host = socket.gethostname().split(".", 1)[0]
    short = secrets.token_hex(3)
    return f"{prefix}-{host}-{os.getpid()}-{short}"


class ConsumerGroup:
    def __init__(
        self,
        bus: object,  # RedisBus or AsyncioBus — both implement the required interface
        *,
        stream: str,
        group: str,
        consumer: str,
        handler: MessageHandler,
        max_retries: int = DEFAULT_MAX_RETRIES,
        claim_idle_ms: int = DEFAULT_CLAIM_IDLE_MS,
        claim_interval_s: float = DEFAULT_CLAIM_INTERVAL_S,
        read_count: int = 16,
        block_ms: int = 1000,
    ) -> None:
        self._bus = bus
        self._stream = stream
        self._group = group
        self._consumer = consumer
        self._handler = handler
        self._max_retries = max_retries
        self._claim_idle_ms = claim_idle_ms
        self._claim_interval_s = claim_interval_s
        self._read_count = read_count
        self._block_ms = block_ms
        self._stop = asyncio.Event()
        self._last_claim_at = 0.0

    async def run(self) -> None:
        """Main loop. Call :meth:`stop` from another task to exit cleanly."""
        await self._bus.ensure_group(self._stream, self._group)
        await self._recover_on_startup()

        loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            # Periodic reclaim catches entries abandoned mid-run (not just startup).
            if loop.time() - self._last_claim_at > self._claim_interval_s:
                await self._claim_idle_entries()
                self._last_claim_at = loop.time()

            delivered = await self._bus.read(
                self._stream,
                self._group,
                self._consumer,
                count=self._read_count,
                block_ms=self._block_ms,
            )
            for msg in delivered:
                await self._dispatch(msg)

    def stop(self) -> None:
        self._stop.set()

    async def _recover_on_startup(self) -> None:
        """Claim any pending entries that the previous process left behind."""
        claimed = await self._bus.claim_pending(
            self._stream,
            self._group,
            self._consumer,
            min_idle_ms=0,  # aggressive: take anything pending at startup
        )
        if claimed:
            logger.info(
                "{} reclaimed {} pending entries on startup", self._consumer, len(claimed)
            )
        for msg in claimed:
            await self._dispatch(msg)

    async def _claim_idle_entries(self) -> None:
        claimed = await self._bus.claim_pending(
            self._stream,
            self._group,
            self._consumer,
            min_idle_ms=self._claim_idle_ms,
        )
        for msg in claimed:
            await self._dispatch(msg)

    async def _dispatch(self, msg: DeliveredMessage) -> None:
        envelope = msg.envelope
        if envelope.retry_count >= self._max_retries:
            await self._dead_letter(msg, reason="retry_limit_exceeded")
            return
        try:
            await self._handler(envelope)
        except Exception as exc:  # noqa: BLE001 — we want to log, not crash
            await self._on_handler_failure(msg, exc)
            return
        await self._bus.ack(msg.stream, self._group, msg.stream_id)

    async def _on_handler_failure(
        self, msg: DeliveredMessage, exc: BaseException
    ) -> None:
        envelope = msg.envelope
        next_retry = envelope.retry_count + 1
        logger.warning(
            "handler failure id={} retry={} error={}: {}",
            envelope.id,
            next_retry,
            type(exc).__name__,
            exc,
        )
        if next_retry >= self._max_retries:
            await self._dead_letter(msg, reason=f"{type(exc).__name__}: {exc}")
            return

        # Republish with an incremented retry_count so the next consumer
        # sees the updated value. Then ACK the original to remove it
        # from pending. Republishing (rather than leaving it pending for
        # XAUTOCLAIM) gives us deterministic retry counting.
        await self._bus.publish(self._stream, envelope.bumped())
        await self._bus.ack(msg.stream, self._group, msg.stream_id)

    async def _dead_letter(self, msg: DeliveredMessage, *, reason: str) -> None:
        await self._bus.send_to_dead(msg.envelope, reason=reason)
        await self._bus.ack(msg.stream, self._group, msg.stream_id)
