"""Channel adapters.

A channel is the bridge between an external transport (HTTP, WebSocket,
IM platform) and the internal bus:

    inbound protocol msg
        -> InboundMessage
        -> gateway: IdentityResolver -> user_id -> Envelope.user_id
        -> XADD bus:inbound

    XREAD bus:outbound:{channel}
        -> OutboundMessage
        -> outbound protocol msg

Envelope ``user_id`` is always filled in by the gateway side (never by
the channel). Downstream code must not trust ``InboundMessage.sender_id``
as an identity claim -- only the gateway's lookup counts.
"""

from sagentclaw.channels.base import (
    BaseChannel,
    InboundMessage,
    OutboundMessage,
)
from sagentclaw.channels.gateway import InboundGateway

__all__ = [
    "BaseChannel",
    "InboundGateway",
    "InboundMessage",
    "OutboundMessage",
]
