"""Channel adapter tests: base channel and inbound gateway."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakeredis import aioredis as fakeredis

from sagentclaw.bus.envelope import Envelope
from sagentclaw.bus.redis_bus import (
    STREAM_INBOUND,
    RedisBus,
)
from sagentclaw.channels.base import BaseChannel, InboundMessage, OutboundMessage
from sagentclaw.channels.gateway import InboundGateway
from sagentclaw.users.asyncio import AsyncIdentityResolver
from sagentclaw.users.db import create_users_engine, make_session_factory
from sagentclaw.users.identity import IdentityResolver
from sagentclaw.users.registry import UserRegistry

# -------------------------------------------------------------------- fixtures


@pytest.fixture
async def bus():
    client = fakeredis.FakeRedis(decode_responses=True)
    yield RedisBus(client)
    await client.aclose()


@pytest.fixture
def user_stack(tmp_path: Path):
    engine = create_users_engine(tmp_path / "users.db")
    factory = make_session_factory(engine)
    registry = UserRegistry(factory)
    resolver = IdentityResolver(factory, registry, auto_register=True)
    async_resolver = AsyncIdentityResolver(resolver)
    return registry, resolver, async_resolver


# -------------------------------------------------------------------- base + gateway


class _DummyChannel(BaseChannel):
    name = "web"
    display_name = "Web"

    async def send(self, message: OutboundMessage) -> None:
        return None


def test_inbound_message_session_id_defaults_to_chat_id() -> None:
    msg = InboundMessage(
        channel="web", sender_id="u1", chat_id="c1", content="hi",
    )
    assert msg.effective_session_id() == "c1"


async def test_gateway_auto_registers_and_publishes(bus, user_stack) -> None:
    _, _, async_resolver = user_stack
    gateway = InboundGateway(bus, async_resolver)
    channel = _DummyChannel()
    msg = InboundMessage(
        channel="web", sender_id="alice", chat_id="c1",
        content="hello", session_id="s1",
    )
    result = await gateway.publish(channel, msg)
    assert result.rejected is None
    assert result.user_id is not None
    assert result.stream_id is not None

    # Envelope is on bus:inbound with gateway-assigned user_id.
    entries = await bus._client.xrange(STREAM_INBOUND)  # type: ignore[attr-defined]
    assert len(entries) == 1
    _, fields = entries[0]
    assert fields["user_id"] == result.user_id
    payload = json.loads(fields["payload"])
    assert payload["text"] == "hello"
    assert payload["session_id"] == "s1"


async def test_gateway_rejects_disabled_user(bus, user_stack) -> None:
    registry, resolver, async_resolver = user_stack
    # Bootstrap: create the user via an initial resolve, then disable them.
    user_id = resolver.resolve("web", "alice")
    registry.set_status(user_id, "disabled")

    gateway = InboundGateway(bus, async_resolver)
    channel = _DummyChannel()
    msg = InboundMessage(
        channel="web", sender_id="alice", chat_id="c1", content="hi",
    )
    result = await gateway.publish(channel, msg)
    assert result.rejected == "disabled"
    assert result.stream_id is None
    entries = await bus._client.xrange(STREAM_INBOUND)  # type: ignore[attr-defined]
    assert entries == []


async def test_gateway_rejects_unknown_identity_when_auto_register_off(bus, tmp_path):
    engine = create_users_engine(tmp_path / "users.db")
    factory = make_session_factory(engine)
    registry = UserRegistry(factory)
    resolver = IdentityResolver(factory, registry, auto_register=False)
    async_resolver = AsyncIdentityResolver(resolver)

    gateway = InboundGateway(bus, async_resolver)
    channel = _DummyChannel()
    msg = InboundMessage(
        channel="web", sender_id="stranger", chat_id="c1", content="hi",
    )
    result = await gateway.publish(channel, msg)
    assert result.rejected == "unknown_identity"


async def test_channel_identity_override() -> None:
    """Channels with richer identity rules override extract_identity."""

    class WecomChannel(BaseChannel):
        name = "wecom"
        display_name = "WeCom"

        async def send(self, message: OutboundMessage) -> None: ...

        def extract_identity(self, message: InboundMessage) -> tuple[str, str]:
            # corpid joins the external id so two tenants with the same
            # openid map to different users.
            corpid = message.metadata.get("corpid", "")
            return self.name, f"{corpid}:{message.sender_id}"

    ch = WecomChannel()
    msg = InboundMessage(
        channel="wecom", sender_id="abc", chat_id="c", content="x",
        metadata={"corpid": "corp42"},
    )
    assert ch.extract_identity(msg) == ("wecom", "corp42:abc")
