"""Abstract bus interface shared by all backend implementations."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from sagentclaw.bus.envelope import Envelope


@runtime_checkable
class AbstractBus(Protocol):
    async def publish(
        self,
        stream: str,
        envelope: Envelope,
        *,
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str: ...

    async def ensure_group(self, stream: str, group: str) -> None: ...

    async def read(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        count: int = 16,
        block_ms: int = 1000,
    ) -> list[Any]: ...

    async def ack(self, stream: str, group: str, stream_id: str) -> None: ...

    async def claim_pending(
        self,
        stream: str,
        group: str,
        consumer: str,
        *,
        min_idle_ms: int,
        count: int = 32,
    ) -> list[Any]: ...

    async def send_to_dead(self, envelope: Envelope, *, reason: str) -> str: ...

    async def close(self) -> None: ...
