"""Cache invalidation broadcaster.

At runtime ``PermissionPolicy`` caches per-user decisions with a short TTL.
When an admin flips a permission, we want that change to take effect
immediately rather than waiting out the TTL.

In Phase 1 the only consumer is the in-process policy cache, so the
default implementation is a trivial local callback fan-out. Phase 2 will
swap the implementation for one that reads/writes a ``bus:control`` Redis
Stream so invalidations fan out across worker processes. The protocol is
kept deliberately narrow (one method, one argument) so the Redis-backed
impl can be a drop-in.
"""

from __future__ import annotations

from collections.abc import Callable
from threading import Lock
from typing import Protocol

InvalidationCallback = Callable[[str], None]


class InvalidationBus(Protocol):
    def publish(self, user_id: str) -> None: ...
    def subscribe(self, callback: InvalidationCallback) -> None: ...


class LocalInvalidationBus:
    """In-process fan-out. All subscribers run on the publisher's thread."""

    def __init__(self) -> None:
        self._subscribers: list[InvalidationCallback] = []
        self._lock = Lock()

    def publish(self, user_id: str) -> None:
        with self._lock:
            callbacks = list(self._subscribers)
        for cb in callbacks:
            cb(user_id)

    def subscribe(self, callback: InvalidationCallback) -> None:
        with self._lock:
            self._subscribers.append(callback)
