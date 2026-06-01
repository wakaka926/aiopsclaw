"""Inbound gateway.

The gateway is the only place that writes ``user_id`` onto envelopes.
Flow:

    raw inbound msg (from a channel) →
    InboundMessage →
    channel.extract_identity → (channel, external_id) →
    IdentityResolver.resolve → user_id →
    Envelope(session_key=…, user_id=…) →
    bus.publish(bus:inbound)

Any identity carried on the raw message is treated as a hint only;
the bound ``user_id`` comes from the identity resolver (which may
auto-register new users, or reject disabled ones).

The gateway is transport-agnostic — tests in ``test_channels.py``
exercise it directly.
"""

from __future__ import annotations

from dataclasses import dataclass

from loguru import logger

from sagentclaw.bus.envelope import Envelope
from sagentclaw.bus.redis_bus import STREAM_INBOUND
from sagentclaw.channels.base import BaseChannel, InboundMessage
from sagentclaw.users.asyncio import AsyncIdentityResolver
from sagentclaw.users.errors import UnknownIdentity, UserDisabled
from sagentclaw.workspace.resolver import make_session_key


@dataclass
class GatewayPublishResult:
    """Telemetry useful for testing. Not needed for production flow."""

    user_id: str | None
    stream_id: str | None
    rejected: str | None = None


class InboundGateway:
    """Resolve identity and publish onto ``bus:inbound``."""

    def __init__(
        self,
        bus: object,  # RedisBus or AsyncioBus — both implement publish()
        identity: AsyncIdentityResolver,
    ) -> None:
        self._bus = bus
        self._identity = identity

    async def publish(
        self,
        channel: BaseChannel,
        message: InboundMessage,
    ) -> GatewayPublishResult:
        ch, external_id = channel.extract_identity(message)
        try:
            user_id = await self._identity.resolve(ch, external_id)
        except UserDisabled as exc:
            logger.warning(
                "rejecting message from disabled user {} on {}:{}",
                exc.user_id, ch, external_id,
            )
            return GatewayPublishResult(
                user_id=exc.user_id, stream_id=None, rejected="disabled",
            )
        except UnknownIdentity as exc:
            logger.info(
                "rejecting message from unknown identity {}:{} (auto_register disabled)",
                exc.channel, exc.external_id,
            )
            return GatewayPublishResult(
                user_id=None, stream_id=None, rejected="unknown_identity",
            )

        session_id = message.effective_session_id()
        session_key = make_session_key(ch, user_id, session_id)
        envelope = Envelope(
            session_key=session_key,
            channel=ch,
            user_id=user_id,
            payload={
                "text": message.content,
                "media": message.media,
                "metadata": message.metadata,
                "chat_id": message.chat_id,
                "session_id": session_id,
            },
        )
        stream_id = await self._bus.publish(STREAM_INBOUND, envelope)
        logger.debug(
            "inbound published id={} session_key={} stream_id={}",
            envelope.id, session_key, stream_id,
        )
        return GatewayPublishResult(user_id=user_id, stream_id=stream_id)
