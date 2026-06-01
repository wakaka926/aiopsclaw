"""Message envelope for the Redis Streams bus.

Every entry on any bus stream is an :class:`Envelope`. The payload is
serialized as JSON in a single ``payload`` field so the Redis schema
stays fixed as the system evolves — new payload types don't require
renaming stream fields or rewriting consumer groups.

Fields (see docs/实施计划.md Phase 2):

    id           external / business id set by the publisher
    session_key  canonical "{channel}:{user_id}:{session_id}"
    channel      duplicated for cheap routing on outbound streams
    user_id      duplicated for audit + permission filtering
    payload      JSON-encoded dict — the actual message body
    ts           publisher-side unix millis
    retry_count  incremented by the consumer group on each redelivery
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


def _now_ms() -> int:
    return int(time.time() * 1000)


def _new_id() -> str:
    return uuid.uuid4().hex


@dataclass
class Envelope:
    session_key: str
    channel: str
    user_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=_new_id)
    ts: int = field(default_factory=_now_ms)
    retry_count: int = 0

    def to_redis_fields(self) -> dict[str, str]:
        """Redis Streams values must be strings. Numbers and JSON go as strings."""
        return {
            "id": self.id,
            "session_key": self.session_key,
            "channel": self.channel,
            "user_id": self.user_id,
            "payload": json.dumps(self.payload, ensure_ascii=False),
            "ts": str(self.ts),
            "retry_count": str(self.retry_count),
        }

    @classmethod
    def from_redis_fields(cls, fields: dict[str, str]) -> "Envelope":
        return cls(
            id=fields["id"],
            session_key=fields["session_key"],
            channel=fields["channel"],
            user_id=fields["user_id"],
            payload=json.loads(fields["payload"]) if fields.get("payload") else {},
            ts=int(fields["ts"]) if "ts" in fields else _now_ms(),
            retry_count=int(fields.get("retry_count", "0")),
        )

    def bumped(self) -> "Envelope":
        """Return a copy with retry_count incremented. Useful when a
        consumer chooses to re-publish rather than leave the message
        pending for XAUTOCLAIM."""
        return Envelope(
            id=self.id,
            session_key=self.session_key,
            channel=self.channel,
            user_id=self.user_id,
            payload=self.payload,
            ts=self.ts,
            retry_count=self.retry_count + 1,
        )
