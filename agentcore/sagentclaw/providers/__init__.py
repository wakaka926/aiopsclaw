"""Provider layer.

Re-exports the canonical types from :mod:`sagentclaw.providers.base`
(ported from sagentclaw) and adds the in-memory :class:`MockProvider` used
by the test suite and the CLI echo mode.

Real providers:
- :class:`OpenAICompatProvider` — vLLM, DeepSeek, any OpenAI-compatible API
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sagentclaw.providers.base import (
    GenerationSettings,
    LLMProvider,
    LLMResponse,
    ToolCallRequest,
)


@dataclass
class ScriptedTurn:
    """One canned response returned by :class:`MockProvider` on a call."""

    content: str | None = None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    finish_reason: str = "stop"


class MockProvider(LLMProvider):
    """In-memory provider driven by a fixed script of turns.

    Used by the test suite and the Phase 7 e2e regression. On each
    :meth:`chat_with_retry` call it pops the next :class:`ScriptedTurn`;
    if the script is exhausted the test is at fault.

    Also supports the simplified ``chat(model=..., messages=..., tools=...,
    on_content_delta=...)`` call pattern used by the runner.
    """

    name = "mock"

    def __init__(self, script: list[ScriptedTurn] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._script: list[ScriptedTurn] = list(script or [])
        self.calls: list[dict[str, Any]] = []

    def enqueue(self, turn: ScriptedTurn) -> None:
        self._script.append(turn)

    def get_default_model(self) -> str:
        return "mock"

    async def chat(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        on_content_delta: Callable[[str], Awaitable[None]] | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        self.calls.append({"model": model, "messages": list(messages), "tools": tools})
        if not self._script:
            raise AssertionError("MockProvider script exhausted")
        turn = self._script.pop(0)
        if on_content_delta and turn.content:
            await on_content_delta(turn.content)
        return LLMResponse(
            content=turn.content,
            tool_calls=list(turn.tool_calls),
            finish_reason=turn.finish_reason,
        )

    # The runner calls provider.chat(); the ported base has
    # chat_with_retry which we override to delegate to chat().
    async def chat_with_retry(self, **kwargs: Any) -> LLMResponse:
        return await self.chat(**kwargs)

    async def chat_stream_with_retry(self, **kwargs: Any) -> LLMResponse:
        return await self.chat(**kwargs)


__all__ = [
    "GenerationSettings",
    "LLMProvider",
    "LLMResponse",
    "MockProvider",
    "ScriptedTurn",
    "ToolCallRequest",
]
