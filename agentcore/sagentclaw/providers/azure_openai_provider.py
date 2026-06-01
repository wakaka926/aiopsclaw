"""Azure OpenAI provider."""

from __future__ import annotations

from typing import Any

from sagentclaw.providers.base import LLMProvider, LLMResponse, ToolCallRequest


class AzureOpenAIProvider(LLMProvider):
    """Azure OpenAI provider using the openai SDK with Azure endpoints."""

    name = "azure_openai"

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
        default_model: str = "gpt-4o",
        api_version: str = "2024-10-21",
        **kwargs: Any,
    ) -> None:
        super().__init__(api_key=api_key, api_base=api_base)
        self._default_model = default_model
        self._api_version = api_version
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                from openai import AsyncAzureOpenAI
            except ImportError as e:
                raise ImportError(
                    "openai SDK is required for AzureOpenAIProvider. "
                    "Install with: pip install openai"
                ) from e
            self._client = AsyncAzureOpenAI(
                api_key=self.api_key,
                azure_endpoint=self.api_base or "",
                api_version=self._api_version,
            )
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

        api_kwargs: dict[str, Any] = {
            "model": effective_model,
            "messages": self._sanitize_empty_content(messages),
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools:
            api_kwargs["tools"] = tools
        if tool_choice:
            api_kwargs["tool_choice"] = tool_choice

        try:
            response = await client.chat.completions.create(**api_kwargs)
            return self._parse_response(response)
        except Exception as exc:
            return LLMResponse(
                content=f"Error: {type(exc).__name__}: {exc}",
                finish_reason="error",
            )

    @staticmethod
    def _parse_response(response: Any) -> LLMResponse:
        choice = response.choices[0]
        message = choice.message

        tool_calls: list[ToolCallRequest] = []
        if message.tool_calls:
            import json
            for tc in message.tool_calls:
                try:
                    args = json.loads(tc.function.arguments)
                except (json.JSONDecodeError, TypeError):
                    args = {}
                tool_calls.append(ToolCallRequest(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=args,
                ))

        finish_reason = "stop"
        if choice.finish_reason == "tool_calls":
            finish_reason = "tool_calls"
        elif choice.finish_reason == "stop":
            finish_reason = "stop"

        usage = {}
        if response.usage:
            usage = {
                "prompt_tokens": response.usage.prompt_tokens or 0,
                "completion_tokens": response.usage.completion_tokens or 0,
            }

        return LLMResponse(
            content=message.content,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
        )
