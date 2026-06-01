"""Redis-backed invalidation bus.

Replaces :class:`sagentclaw.users.invalidation.LocalInvalidationBus` in
multi-worker deployments. Publishers XADD onto ``bus:control:invalidate``;
every worker runs a listener task that ``XREAD``s from the tail and
invokes local subscribers (typically :class:`PermissionPolicy.invalidate`).

Protocol:

    stream: bus:control:invalidate
    fields: { user_id: "u_abc" }

There is no consumer group — every worker should see every invalidation,
not share them. We track the read cursor per-process in memory (``$``
on first read) so restarts don't replay old events.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from threading import Lock

from loguru import logger
from redis.asyncio import Redis

from sagentclaw.users.invalidation import InvalidationCallback

STREAM_CONTROL_INVALIDATE = "bus:control:invalidate"
MAXLEN_INVALIDATE = 1000


class RedisInvalidationBus:
    """Cross-process invalidation fan-out.

    Call :meth:`start` once at worker boot, :meth:`stop` at shutdown.
    Thread-safe ``subscribe`` so ``PermissionPolicy`` can register from
    any init order.
    """

    def __init__(self, client: Redis) -> None:
        self._client = client
        self._subscribers: list[InvalidationCallback] = []
        self._lock = Lock()
        self._task: asyncio.Task[None] | None = None
        self._cursor: str = "$"
        self._stop = asyncio.Event()

    async def publish(self, user_id: str) -> None:
        await self._client.xadd(
            STREAM_CONTROL_INVALIDATE,
            {"user_id": user_id},
            maxlen=MAXLEN_INVALIDATE,
            approximate=True,
        )

    def subscribe(self, callback: InvalidationCallback) -> None:
        with self._lock:
            self._subscribers.append(callback)

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        # Pin the starting cursor to the current tail before the listener
        # task runs. Without this the listener would resolve ``$`` on its
        # first XREAD, which may be *after* a publish that raced with
        # start() and would silently miss that event.
        self._cursor = await self._tail_id()
        self._task = asyncio.create_task(self._run(), name="redis-invalidation-listener")

    async def _tail_id(self) -> str:
        """Return the id of the last entry in the stream (or "0-0" if empty)."""
        entries = await self._client.xrevrange(
            STREAM_CONTROL_INVALIDATE, count=1
        )
        if not entries:
            return "0-0"
        last_id, _ = entries[0]
        return last_id

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stop.set()
        task, self._task = self._task, None
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass

    async def _run(self) -> None:
        """Listener loop. Only reads new entries (cursor starts at ``$``)."""
        while not self._stop.is_set():
            try:
                response = await self._client.xread(
                    streams={STREAM_CONTROL_INVALIDATE: self._cursor},
                    block=1000,
                    count=16,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — log and retry
                logger.warning("invalidation listener error, retrying: {}", exc)
                await asyncio.sleep(1.0)
                continue

            for _stream, entries in response or []:
                for stream_id, fields in entries:
                    self._cursor = stream_id
                    user_id = fields.get("user_id")
                    if not user_id:
                        continue
                    self._fan_out(user_id)

    def _fan_out(self, user_id: str) -> None:
        with self._lock:
            callbacks = list(self._subscribers)
        for cb in callbacks:
            try:
                cb(user_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("invalidation subscriber raised: {}", exc)


def sync_publisher(bus: RedisInvalidationBus) -> Callable[[str], None]:
    """Return a sync function that publishes on a best-effort basis.

    Useful from the Admin CLI which lives in sync-land. Fire-and-forget:
    if the event loop is elsewhere, we schedule on the running loop or
    fall back to asyncio.run for short-lived CLI processes.
    """

    def _publish(user_id: str) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(bus.publish(user_id))
            return
        loop.create_task(bus.publish(user_id))

    return _publish
