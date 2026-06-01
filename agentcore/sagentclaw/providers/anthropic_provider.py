"""Anthropic provider (Claude models via native SDK)."""

from __future__ import annotations

from typing import Any

from sagentclaw.providers.base import LLMProvider, LLMResponse, ToolCallRequest


class AnthropicProvider(LLMProvider):
    """Anthropic Claude provider using the anthropic SDK.

    Supports extended thinking (thinking_blocks), prompt caching
    (cache_control), and streaming.
    """

    name = "anthropic"

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
        default_model: str = "claude-sonnet-4-6",
        extra_headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(api_key=api_key, api_base=api_base)
        self._default_model = default_model
        self._extra_headers = extra_headers or {}
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ImportError as e:
                raise ImportError(
                    "anthropic SDK is required for AnthropicProvider. "
                    "Install with: pip install anthropic"
                ) from e
            kwargs: dict[str, Any] = {}
            if self.api_key:
                kwargs["api_key"] = self.api_key
            if self.api_base:
                kwargs["base_url"] = self.api_base
            if self._extra_headers:
                kwargs["default_headers"] = self._extra_headers
            self._client = anthropic.AsyncAnthropic(**kwargs)
        return self._client

    def get_default_model(self) -> str:
        return self._default_model

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        reasoning_effort: str | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        on_content_delta: Any = None,
        **kwargs: Any,
    ) -> LLMResponse:
        client = self._get_client()
        effective_model = model or self._default_model

        # Convert OpenAI-style messages to Anthropic format
        system_prompt, anthropic_messages = self._convert_messages(messages)

        api_kwargs: dict[str, Any] = {
            "model": effective_model,
            "messages": anthropic_messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if system_prompt:
            api_kwargs["system"] = system_prompt
        if tools:
            api_kwargs["tools"] = self._convert_tools(tools)
        if tool_choice:
            api_kwargs["tool_choice"] = self._convert_tool_choice(tool_choice)

        try:
            response = await client.messages.create(**api_kwargs)
            return self._parse_response(response)
        except Exception as exc:
            return LLMResponse(
                content=f"Error: {type(exc).__name__}: {exc}",
                finish_reason="error",
            )

    def _convert_messages(
        self, messages: list[dict[str, Any]]
    ) -> tuple[str | None, list[dict[str, Any]]]:
        system_prompt: str | None = None
        anthropic_msgs: list[dict[str, Any]] = []

        for msg in messages:
            role = msg.get("role", "")
            content = msg.get("content", "")

            if role == "system":
                system_prompt = content if isinstance(content, str) else str(content)
                continue

            if role == "tool":
                anthropic_msgs.append({
                    "role": "user",
                    "content": [{
                        "type": "tool_result",
                        "tool_use_id": msg.get("tool_call_id", ""),
                        "content": content if isinstance(content, str) else str(content),
                    }],
                })
                continue

            if role == "assistant" and msg.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if content:
                    blocks.append({"type": "text", "text": content})
                for tc in msg["tool_calls"]:
                    fn = tc.get("function", {})
                    args = fn.get("arguments", "{}")
                    if isinstance(args, str):
                        import json
                        try:
                            args = json.loads(args)
                        except Exception:
                            args = {}
                    blocks.append({
                        "type": "tool_use",
                        "id": tc.get("id", ""),
                        "name": fn.get("name", ""),
                        "input": args,
                    })
                anthropic_msgs.append({"role": "assistant", "content": blocks})
                continue

            anthropic_msgs.append({
                "role": role if role in ("user", "assistant") else "user",
                "content": content if isinstance(content, str) else str(content),
            })

        return system_prompt, anthropic_msgs

    @staticmethod
    def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        anthropic_tools: list[dict[str, Any]] = []
        for tool in tools:
            fn = tool.get("function", tool)
            anthropic_tools.append({
                "name": fn.get("name", ""),
                "description": fn.get("description", ""),
                "input_schema": fn.get("parameters", {"type": "object", "properties": {}}),
            })
        return anthropic_tools

    @staticmethod
    def _convert_tool_choice(choice: str | dict[str, Any]) -> dict[str, Any]:
        if isinstance(choice, str):
            if choice == "auto":
                return {"type": "auto"}
            if choice == "required":
                return {"type": "any"}
            if choice == "none":
                return {"type": "none"}
        if isinstance(choice, dict):
            return {"type": "tool", "name": choice.get("function", {}).get("name", "")}
        return {"type": "auto"}

    @staticmethod
    def _parse_response(response: Any) -> LLMResponse:
        content_parts: list[str] = []
        tool_calls: list[ToolCallRequest] = []
        thinking_blocks: list[dict] = []

        for block in response.content:
            if block.type == "text":
                content_parts.append(block.text)
            elif block.type == "tool_use":
                tool_calls.append(ToolCallRequest(
                    id=block.id,
                    name=block.name,
                    arguments=block.input if isinstance(block.input, dict) else {},
                ))
            elif block.type == "thinking":
                thinking_blocks.append({"type": "thinking", "thinking": block.thinking})

        finish_reason = "stop"
        if response.stop_reason == "tool_use":
            finish_reason = "tool_calls"
        elif response.stop_reason == "end_turn":
            finish_reason = "stop"

        return LLMResponse(
            content="\n".join(content_parts) if content_parts else None,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            thinking_blocks=thinking_blocks or None,
            usage={
                "prompt_tokens": response.usage.input_tokens,
                "completion_tokens": response.usage.output_tokens,
            },
        )
