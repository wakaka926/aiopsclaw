"""Bus factory — select backend from settings."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sagentclaw.config.schema import Settings


def create_bus(settings: "Settings") -> object:
    """Return an AsyncioBus or RedisBus depending on settings.bus_backend."""
    if settings.bus_backend == "redis":
        from redis.asyncio import Redis

        from sagentclaw.bus.redis_bus import RedisBus

        client = Redis.from_url(settings.redis_url, decode_responses=True)
        return RedisBus(client), client
    else:
        from sagentclaw.bus.asyncio_bus import AsyncioBus

        bus = AsyncioBus()
        return bus, None
