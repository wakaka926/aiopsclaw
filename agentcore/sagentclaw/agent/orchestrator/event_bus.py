"""Per-session event bus for real-time orchestrator visualisation.

Usage (server side)::

    bus = EventBus()
    queue = bus.subscribe("session-123")
    # pass queue to SSE response handler
    # handler loops: event = await queue.get()

    # Orchestrator publishes:
    await bus.publish("session-123", OrchestratorEvent("task_tree_updated", {...}))
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Literal

EventType = Literal[
    "task_tree_updated",
    "subagent_status",
    "conflict_detected",
    "human_gate",
    "human_gate_resolved",
    "orchestrator_completed",
]


@dataclass
class OrchestratorEvent:
    type: EventType
    data: dict[str, Any]


class EventBus:
    """Lightweight pub/sub bus scoped to sessions.

    Each session has zero or more subscriber queues.  When an orchestrator
    publishes an event, every subscriber queue for that session receives it.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, list[asyncio.Queue[OrchestratorEvent]]] = {}
        self._lock = asyncio.Lock()

    async def subscribe(self, session_id: str) -> asyncio.Queue[OrchestratorEvent]:
        """Register a new subscriber for *session_id*.

        Returns an ``asyncio.Queue`` the caller should ``await queue.get()`` on.
        """
        queue: asyncio.Queue[OrchestratorEvent] = asyncio.Queue()
        async with self._lock:
            self._subscribers.setdefault(session_id, []).append(queue)
        return queue

    async def unsubscribe(self, session_id: str, queue: asyncio.Queue[OrchestratorEvent]) -> None:
        """Remove a subscriber queue."""
        async with self._lock:
            subs = self._subscribers.get(session_id, [])
            if queue in subs:
                subs.remove(queue)
            if not subs:
                self._subscribers.pop(session_id, None)

    async def publish(self, session_id: str, event: OrchestratorEvent) -> None:
        """Publish *event* to all subscribers of *session_id*."""
        async with self._lock:
            queues = list(self._subscribers.get(session_id, []))
        for q in queues:
            q.put_nowait(event)

    async def cleanup_session(self, session_id: str) -> None:
        """Remove all subscribers for a finished session."""
        async with self._lock:
            self._subscribers.pop(session_id, None)
