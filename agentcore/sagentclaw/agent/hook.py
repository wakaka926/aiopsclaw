"""Hook interfaces used by the ported progress-event helpers.

The reference sagentclaw runtime has a rich AgentHook with many methods;
our runner uses simpler checkpoint callbacks. We only need enough shape
here to let the ported :mod:`sagentclaw.utils.progress_events` helpers
import cleanly and receive per-iteration context from whatever runner
chooses to feed them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AgentHookContext:
    """Per-iteration context fed to hook-aware helpers."""

    iteration: int = 0
    messages: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[Any] = field(default_factory=list)
    tool_results: list[Any] = field(default_factory=list)
    tool_events: list[dict[str, Any]] = field(default_factory=list)
    response: Any | None = None
    usage: dict[str, int] = field(default_factory=dict)
    final_content: str | None = None
    error: str | None = None
    stop_reason: str | None = None
    streamed_content: bool = False


class AgentHook:
    """Stub hook. Subclasses override what they need; defaults are no-ops."""

    def wants_streaming(self) -> bool:
        return False

    async def before_iteration(self, context: AgentHookContext) -> None: ...
    async def before_execute_tools(self, context: AgentHookContext) -> None: ...
    async def after_iteration(self, context: AgentHookContext) -> None: ...
    async def on_stream(self, context: AgentHookContext, delta: str) -> None: ...
    async def on_stream_end(self, context: AgentHookContext, *, resuming: bool = False) -> None: ...

    def finalize_content(self, context: AgentHookContext, content: str | None) -> str:
        return content or ""
