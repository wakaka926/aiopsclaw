"""Per-session serial execution lane.

Within one worker process, messages that belong to the same session_key
must run serially: the agent loop writes thinking blocks + tool results
into one session file, and two concurrent runs would interleave into
garbage.

The lane layer owns that discipline. Each lane is an ``asyncio.Queue``
drained by a single worker coroutine; concurrency across sessions
happens by having many lanes, not many runners per lane.

Idle lanes are reaped after ``idle_ttl_s`` seconds so memory doesn't
grow with the tail of user distributions.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from loguru import logger

from sagentclaw.bus.envelope import Envelope

Handler = Callable[[Envelope], Awaitable[Any]]


@dataclass
class _Lane:
    queue: asyncio.Queue[Envelope | None]
    task: asyncio.Task[None]
    last_active: float


class SessionLanes:
    """Pool of per-session_key execution lanes."""

    def __init__(
        self,
        handler: Handler,
        *,
        idle_ttl_s: float = 300.0,
    ) -> None:
        self._handler = handler
        self._idle_ttl_s = idle_ttl_s
        self._lanes: dict[str, _Lane] = {}
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()

    async def submit(self, envelope: Envelope) -> None:
        async with self._lock:
            lane = self._lanes.get(envelope.session_key)
            if lane is None:
                lane = self._spawn_lane(envelope.session_key)
            lane.last_active = time.monotonic()
        await lane.queue.put(envelope)

    async def drain_and_close(self) -> None:
        """Ask every lane to stop after finishing in-flight work."""
        self._stop.set()
        async with self._lock:
            lanes = list(self._lanes.items())
        for _key, lane in lanes:
            await lane.queue.put(None)
        for _key, lane in lanes:
            try:
                await lane.task
            except Exception:  # noqa: BLE001
                logger.exception("lane task crashed during shutdown")

    async def sweep_idle(self) -> int:
        """Drop lanes whose queue is empty and whose last activity is
        older than ``idle_ttl_s``. Returns the number of lanes reaped."""
        now = time.monotonic()
        reaped = 0
        async with self._lock:
            for key, lane in list(self._lanes.items()):
                if (
                    lane.queue.empty()
                    and now - lane.last_active > self._idle_ttl_s
                ):
                    await lane.queue.put(None)
                    try:
                        await lane.task
                    except Exception:  # noqa: BLE001
                        logger.exception("reaped lane task crashed")
                    self._lanes.pop(key, None)
                    reaped += 1
        return reaped

    def active_lane_count(self) -> int:
        return len(self._lanes)

    # ------------------------------------------------------------------ internal

    def _spawn_lane(self, session_key: str) -> _Lane:
        queue: asyncio.Queue[Envelope | None] = asyncio.Queue()
        task = asyncio.create_task(
            self._run_lane(session_key, queue),
            name=f"lane-{session_key}",
        )
        lane = _Lane(queue=queue, task=task, last_active=time.monotonic())
        self._lanes[session_key] = lane
        return lane

    async def _run_lane(
        self,
        session_key: str,
        queue: asyncio.Queue[Envelope | None],
    ) -> None:
        while True:
            envelope = await queue.get()
            if envelope is None:
                return
            try:
                await self._handler(envelope)
            except Exception:  # noqa: BLE001
                # Let the handler decide retries/dead-letter; lanes only
                # guarantee ordering within a session, not at-least-once.
                logger.exception(
                    "lane handler failed session_key={} id={}",
                    session_key, envelope.id,
                )
