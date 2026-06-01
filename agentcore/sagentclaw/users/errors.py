"""Shared exception types for the users subsystem."""

from __future__ import annotations

from sagentclaw.utils.errors import SAgentError


class UnknownIdentity(SAgentError):
    """Raised when (channel, external_id) has no mapping and auto_register is off."""

    def __init__(self, channel: str, external_id: str) -> None:
        super().__init__(f"unknown identity: {channel}:{external_id}")
        self.channel = channel
        self.external_id = external_id


class UserDisabled(SAgentError):
    """Raised when a resolved user's status is not ``active``."""

    def __init__(self, user_id: str) -> None:
        super().__init__(f"user is disabled: {user_id}")
        self.user_id = user_id
