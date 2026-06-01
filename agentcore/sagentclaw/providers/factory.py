"""Create LLM providers from Settings."""

from __future__ import annotations

import os
from typing import Any

from sagentclaw.config.schema import ProviderEntry, Settings
from sagentclaw.providers.base import GenerationSettings, LLMProvider
from sagentclaw.providers.registry import find_by_name


def _resolve_credentials(
    settings: Settings, provider_name: str
) -> tuple[str | None, str | None, dict[str, str] | None, dict[str, Any] | None]:
    """Resolve (api_key, api_base, extra_headers, extra_body) for *provider_name*.

    Precedence: per-provider config block → SAGENTCLAW_* env → provider spec env_key.
    """
    spec = find_by_name(provider_name)
    entry: ProviderEntry | None = settings.provider_config(provider_name)

    api_key: str | None = entry.api_key if entry else None
    api_base: str | None = entry.api_base if entry else None
    extra_headers = entry.extra_headers if entry else None
    extra_body = entry.extra_body if entry else None

    if not api_key:
        env_api_key = os.environ.get("SAGENTCLAW_API_KEY")
        if env_api_key:
            api_key = env_api_key
        elif spec and spec.env_key:
            api_key = os.environ.get(spec.env_key)

    if not api_base:
        env_api_base = os.environ.get("SAGENTCLAW_API_BASE")
        if env_api_base:
            api_base = env_api_base
        elif spec and spec.default_api_base:
            api_base = spec.default_api_base

    return api_key, api_base, extra_headers, extra_body


def make_provider(settings: Settings) -> LLMProvider:
    """Create the LLM provider implied by settings."""
    provider_name = settings.default_provider
    model = settings.default_model or ""
    spec = find_by_name(provider_name)
    backend = spec.backend if spec else "openai_compat"

    api_key, api_base, extra_headers, extra_body = _resolve_credentials(
        settings, provider_name,
    )

    if backend == "anthropic":
        from sagentclaw.providers.anthropic_provider import AnthropicProvider

        return AnthropicProvider(
            api_key=api_key,
            api_base=api_base,
            default_model=model or "claude-sonnet-4-6",
            extra_headers=extra_headers,
        )

    if backend == "azure_openai":
        from sagentclaw.providers.azure_openai_provider import AzureOpenAIProvider

        if not api_key or not api_base:
            raise ValueError("Azure OpenAI requires api_key and api_base.")
        return AzureOpenAIProvider(
            api_key=api_key,
            api_base=api_base,
            default_model=model or "gpt-4o",
        )

    if backend == "bedrock":
        from sagentclaw.providers.bedrock_provider import BedrockProvider

        entry = settings.provider_config(provider_name)
        return BedrockProvider(
            api_key=api_key,
            api_base=api_base,
            default_model=model or "anthropic.claude-sonnet-4-6-20250514-v1:0",
            region=entry.region if entry else None,
            profile=entry.profile if entry else None,
            extra_body=extra_body,
        )

    # Default: openai_compat (covers vLLM, DeepSeek, DashScope, Ollama, etc.)
    from sagentclaw.providers.openai_compat_provider import OpenAICompatProvider

    return OpenAICompatProvider(
        api_key=api_key or "dummy",
        api_base=api_base,
        default_model=model,
        spec=spec,
        extra_headers=extra_headers,
        extra_body=extra_body,
        request_timeout_s=settings.llm_request_timeout_s,
        responses_failure_threshold=settings.llm_responses_failure_threshold,
        responses_probe_interval_s=settings.llm_responses_probe_interval_s,
    )


def load_provider(settings: Settings) -> LLMProvider:
    """Convenience: create provider and apply generation defaults."""
    provider = make_provider(settings)
    provider.generation = GenerationSettings()
    return provider
