"""AWS Bedrock provider (Converse API)."""

from __future__ import annotations

import json
from typing import Any

from loguru import logger

from sagentclaw.providers.base import LLMProvider, LLMResponse, ToolCallRequest


class BedrockProvider(LLMProvider):
    """AWS Bedrock provider using the Converse API via boto3."""

    name = "bedrock"

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
        default_model: str = "anthropic.claude-sonnet-4-6-20250514-v1:0",
        region: str | None = None,
        profile: str | None = None,
        extra_body: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(api_key=api_key, api_base=api_base)
        self._default_model = default_model
        self._region = region or "us-east-1"
        self._profile = profile
        self._extra_body = extra_body or {}
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import boto3
            except ImportError as e:
                raise ImportError(
                    "boto3 is required for BedrockProvider. "
                    "Install with: pip install boto3"
                ) from e
            session_kwargs: dict[str, Any] = {}
            if self._profile:
                session_kwargs["profile_name"] = self._profile
            if self._region:
                session_kwargs["region_name"] = self._region
            session = boto3.Session(**session_kwargs)
            client_kwargs: dict[str, Any] = {"service_name": "bedrock-runtime"}
            if self.api_base:
                client_kwargs["endpoint_url"] = self.api_base
            self._client = session.client(**client_kwargs)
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
        import asyncio

        client = self._get_client()
        effective_model = model or self._default_model

        system_blocks, converse_messages = self._convert_messages(messages)

        api_kwargs: dict[str, Any] = {
            "modelId": effective_model,
            "messages": converse_messages,
            "inferenceConfig": {
                "maxTokens": max_tokens,
                "temperature": temperature,
            },
        }
        if system_blocks:
            api_kwargs["system"] = system_blocks
        if tools:
            api_kwargs["toolConfig"] = {
                "tools": self._convert_tools(tools),
            }

        try:
            response = await asyncio.to_thread(client.converse, **api_kwargs)
            return self._parse_response(response)
        except Exception as exc:
            logger.warning("Bedrock error: {}", exc)
            return LLMResponse(
                content=f"Error: {type(exc).__name__}: {exc}",
                finish_reason="error",
            )

    def _convert_messages(
        self, messages: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        system_blocks: list[dict[str, Any]] = []
        converse_msgs: list[dict[str, Any]] = []

        for msg in messages:
            role = msg.get("role", "")
            content = msg.get("content", "")

            if role == "system":
                text = content if isinstance(content, str) else str(content)
                system_blocks.append({"text": text})
                continue

            if role == "tool":
                converse_msgs.append({
                    "role": "user",
                    "content": [{
                        "toolResult": {
                            "toolUseId": msg.get("tool_call_id", ""),
                            "content": [{"text": content if isinstance(content, str) else str(content)}],
                        }
                    }],
                })
                continue

            if role == "assistant" and msg.get("tool_calls"):
                blocks: list[dict[str, Any]] = []
                if content:
                    blocks.append({"text": content if isinstance(content, str) else str(content)})
                for tc in msg["tool_calls"]:
                    fn = tc.get("function", {})
                    args = fn.get("arguments", "{}")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except Exception:
                            args = {}
                    blocks.append({
                        "toolUse": {
                            "toolUseId": tc.get("id", ""),
                            "name": fn.get("name", ""),
                            "input": args,
                        }
                    })
                converse_msgs.append({"role": "assistant", "content": blocks})
                continue

            text = content if isinstance(content, str) else str(content)
            converse_msgs.append({
                "role": role if role in ("user", "assistant") else "user",
                "content": [{"text": text}],
            })

        return system_blocks, converse_msgs

    @staticmethod
    def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        bedrock_tools: list[dict[str, Any]] = []
        for tool in tools:
            fn = tool.get("function", tool)
            bedrock_tools.append({
                "toolSpec": {
                    "name": fn.get("name", ""),
                    "description": fn.get("description", ""),
                    "inputSchema": {
                        "json": fn.get("parameters", {"type": "object", "properties": {}}),
                    },
                }
            })
        return bedrock_tools

    @staticmethod
    def _parse_response(response: dict[str, Any]) -> LLMResponse:
        output = response.get("output", {})
        message = output.get("message", {})
        content_blocks = message.get("content", [])

        content_parts: list[str] = []
        tool_calls: list[ToolCallRequest] = []

        for block in content_blocks:
            if "text" in block:
                content_parts.append(block["text"])
            elif "toolUse" in block:
                tu = block["toolUse"]
                tool_calls.append(ToolCallRequest(
                    id=tu.get("toolUseId", ""),
                    name=tu.get("name", ""),
                    arguments=tu.get("input", {}),
                ))

        stop_reason = response.get("stopReason", "end_turn")
        finish_reason = "tool_calls" if stop_reason == "tool_use" else "stop"

        usage_info = response.get("usage", {})
        return LLMResponse(
            content="\n".join(content_parts) if content_parts else None,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage={
                "prompt_tokens": usage_info.get("inputTokens", 0),
                "completion_tokens": usage_info.get("outputTokens", 0),
            },
        )
