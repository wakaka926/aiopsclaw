"""Protocol-agnostic channel base.

Channels must implement two things:

- :meth:`extract_identity` — translate a raw inbound message into a
  ``(channel, external_id)`` pair so the gateway can resolve it to a
  ``user_id`` before publishing to the bus. Defaulting to
  ``(self.name, str(raw.sender_id))`` works for most transports; IM
  platforms that distinguish bot user ids, workspace ids, etc. should
  override it.
- :meth:`send` / optional :meth:`send_delta` — deliver an
  :class:`OutboundMessage` back to the user. Nothing about the bus
  leaks here: the channel manager subscribes to
  ``bus:outbound:{channel}`` and translates envelopes into
  :class:`OutboundMessage` before calling ``send``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class InboundMessage:
    """Raw message as received by the channel before identity resolution."""

    channel: str
    sender_id: str
    chat_id: str
    content: str
    session_id: str | None = None
    media: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def effective_session_id(self) -> str:
        """Use ``chat_id`` as the session id when the channel does not
        expose an explicit session concept — one chat = one session is
        the sensible default for IM platforms."""
        return self.session_id or self.chat_id


@dataclass
class OutboundMessage:
    """A reply the worker wants delivered through a channel."""

    channel: str
    chat_id: str
    text: str
    session_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    # When True, ``text`` is a streaming delta rather than a complete
    # message. Channels that don't support streaming should coalesce
    # and send one final message.
    delta: bool = False


class BaseChannel(ABC):
    """Abstract channel interface."""

    name: str = "base"
    display_name: str = "Base"

    def __init__(self, config: Any | None = None) -> None:
        self.config = config or {}
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running

    # -- identity ------------------------------------------------------------

    def extract_identity(self, message: InboundMessage) -> tuple[str, str]:
        """Map an inbound raw message to ``(channel, external_id)``."""
        return self.name, str(message.sender_id)

    # -- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        self._running = True

    async def stop(self) -> None:
        self._running = False

    # -- outbound ------------------------------------------------------------

    @abstractmethod
    async def send(self, message: OutboundMessage) -> None:
        """Deliver a completed reply. Must raise on failure so the caller
        can apply retry policy."""

    async def send_delta(self, message: OutboundMessage) -> None:
        """Optional streaming delta hook. Default implementation is a
        no-op; channels that stream override it."""
        return None
