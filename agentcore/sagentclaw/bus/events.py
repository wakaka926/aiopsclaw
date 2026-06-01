"""Bus event compatibility shim for ported tools.

Ported tools import ``OutboundMessage`` / ``InboundMessage`` from
``sagentclaw.bus.events``. The canonical symbols in our codebase live on
:mod:`sagentclaw.channels.base` — this module re-exports them plus the
extra fields (``reply_to``, ``buttons``, ``session_key`` property,
``user_workspace``) that the ported tools expect but our channels
didn't carry.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass
class InboundMessage:
    """Message received from a chat channel — sagentclaw-shaped."""

    channel: str
    sender_id: str
    chat_id: str
    content: str
    timestamp: datetime = field(default_factory=datetime.now)
    media: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    session_key_override: str | None = None
    user_workspace: Path | None = None

    @property
    def session_key(self) -> str:
        return self.session_key_override or f"{self.channel}:{self.chat_id}"


@dataclass
class OutboundMessage:
    """Message to send to a chat channel — sagentclaw-shaped."""

    channel: str
    chat_id: str
    content: str
    reply_to: str | None = None
    media: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    buttons: list[list[str]] = field(default_factory=list)


__all__ = ["InboundMessage", "OutboundMessage"]
