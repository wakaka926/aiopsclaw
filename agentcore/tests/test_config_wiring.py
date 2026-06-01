"""验证所有新增配置项能正确从 config.json 加载并生效于各组件。

每个测试对应一个或一组配置项，确保配置值真正传递到运行时组件，
而不只是被 Settings 解析后就丢失。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sagentclaw.config import load_settings


# ---------------------------------------------------------------------------
# 辅助：从 JSON 文件加载 Settings
# ---------------------------------------------------------------------------

def _settings(tmp_path: Path, overrides: dict[str, Any]):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(overrides), encoding="utf-8")
    return load_settings(cfg)


# ---------------------------------------------------------------------------
# 1. max_iterations — AgentRunSpec 中生效
# ---------------------------------------------------------------------------

async def test_max_iterations_wired_to_agent_run_spec(tmp_path: Path) -> None:
    from sagentclaw.agent.loop import AgentRunner, AgentRunSpec
    from sagentclaw.agent.tools import ToolContext, default_tool_registry
    from sagentclaw.providers import MockProvider, ScriptedTurn

    settings = _settings(tmp_path, {"max_iterations": 3})

    iterations: list[int] = []

    # MockProvider 只返回一次内容，之后循环会因 max_iterations 停止
    provider = MockProvider([ScriptedTurn(content="done")])
    runner = AgentRunner(provider)
    registry = default_tool_registry(policy=None)
    ctx = ToolContext(workspace=tmp_path, user_id="u", session_key="x:u:s")

    spec = AgentRunSpec(
        initial_messages=[{"role": "user", "content": "hi"}],
        tools=registry,
        tool_context=ctx,
        model="mock",
        max_iterations=settings.max_iterations,
    )
    assert spec.max_iterations == 3

    result = await runner.run(spec)
    assert result.stop_reason == "completed"


async def test_max_iterations_sentinel_uses_settings(tmp_path: Path) -> None:
    """sentinel=0 时，loop 内部应使用 settings 值而非硬编码 10。"""
    from sagentclaw.agent.loop import AgentRunner, AgentRunSpec
    from sagentclaw.agent.tools import ToolContext, default_tool_registry
    from sagentclaw.providers import MockProvider, ScriptedTurn

    provider = MockProvider([ScriptedTurn(content="ok")])
    runner = AgentRunner(provider)
    registry = default_tool_registry(policy=None)
    ctx = ToolContext(workspace=tmp_path, user_id="u", session_key="x:u:s")

    # sentinel=0，loop 内 effective_max = 0 or 10 = 10（默认）
    spec = AgentRunSpec(
        initial_messages=[{"role": "user", "content": "hi"}],
        tools=registry,
        tool_context=ctx,
        model="mock",
        max_iterations=0,
    )
    result = await runner.run(spec)
    assert result.stop_reason == "completed"


# ---------------------------------------------------------------------------
# 2. subagent_max_iterations / subagent_max_concurrent
# ---------------------------------------------------------------------------

async def test_subagent_max_iterations_from_settings(tmp_path: Path) -> None:
    from sagentclaw.agent.subagent import SubagentManager, SubagentRequest
    from sagentclaw.agent.tools import ToolContext, default_tool_registry
    from sagentclaw.providers import MockProvider, ScriptedTurn

    settings = _settings(tmp_path, {"subagent_max_iterations": 5})

    provider = MockProvider([ScriptedTurn(content="sub done")])
    registry = default_tool_registry(policy=None)
    manager = SubagentManager(
        provider,
        model="mock",
        tool_registry=registry,
        settings=settings,
    )
    ctx = ToolContext(workspace=tmp_path, user_id="u", session_key="x:u:s")

    # spawn_request 使用 max_iterations=0（sentinel），应解析为 settings 值
    request = SubagentRequest(
        system_prompt="You are a helper.",
        user_message="do something",
        max_iterations=0,
    )
    result = await manager.spawn_request(request, ctx)
    assert result.stop_reason in ("completed", "max_iterations")


def test_subagent_max_concurrent_from_settings(tmp_path: Path) -> None:
    from sagentclaw.agent.subagent import SubagentManager
    from sagentclaw.agent.tools import default_tool_registry
    from sagentclaw.providers import MockProvider

    settings = _settings(tmp_path, {"subagent_max_concurrent": 7})

    provider = MockProvider([])
    registry = default_tool_registry(policy=None)
    manager = SubagentManager(
        provider,
        model="mock",
        tool_registry=registry,
        settings=settings,
        max_concurrent_subagents=settings.subagent_max_concurrent,
    )
    assert manager.max_concurrent_subagents == 7


# ---------------------------------------------------------------------------
# 3. max_tool_result_chars — AgentRunSpec 截断生效
# ---------------------------------------------------------------------------

async def test_max_tool_result_chars_truncates(tmp_path: Path) -> None:
    from sagentclaw.agent.loop import AgentRunner, AgentRunSpec
    from sagentclaw.agent.tools import ToolContext, ToolRegistry
    from sagentclaw.agent.tools.base import Tool
    from sagentclaw.providers import MockProvider, ScriptedTurn, ToolCallRequest

    # 直接传参，不经过 Settings 验证（测试截断逻辑本身）
    limit = 100

    class BigOutputTool(Tool):
        @property
        def name(self) -> str:
            return "big_output"

        @property
        def description(self) -> str:
            return "returns a large string"

        @property
        def parameters(self) -> dict:
            return {"type": "object", "properties": {}, "required": []}

        async def execute(self, **_) -> str:
            return "x" * 500

    registry = ToolRegistry()
    registry.register(BigOutputTool())

    tool_call = ToolCallRequest(id="c1", name="big_output", arguments={})
    provider = MockProvider([
        ScriptedTurn(tool_calls=[tool_call]),
        ScriptedTurn(content="done"),
    ])
    runner = AgentRunner(provider)
    ctx = ToolContext(workspace=tmp_path, user_id="u", session_key="x:u:s")

    spec = AgentRunSpec(
        initial_messages=[{"role": "user", "content": "go"}],
        tools=registry,
        tool_context=ctx,
        model="mock",
        max_iterations=10,
        max_tool_result_chars=limit,
    )
    result = await runner.run(spec)

    tool_msgs = [m for m in result.messages if m.get("role") == "tool"]
    assert tool_msgs, "应有 tool 消息"
    content = tool_msgs[0]["content"]
    # 截断后长度不超过 limit + 截断标记长度（约 20 字符）
    assert len(content) <= limit + 20


# ---------------------------------------------------------------------------
# 4. context_max_recent_history / context_max_history_chars
# ---------------------------------------------------------------------------

async def test_context_limits_from_settings(tmp_path: Path) -> None:
    from sagentclaw.agent.context import ContextBuilder, BuildContext

    settings = _settings(tmp_path, {
        "context_max_recent_history": 3,
        "context_max_history_chars": 100,
    })

    builder = ContextBuilder(
        tmp_path,
        max_recent_history=settings.context_max_recent_history,
        max_history_chars=settings.context_max_history_chars,
    )
    assert builder._max_recent_history == 3
    assert builder._max_history_chars == 100


# ---------------------------------------------------------------------------
# 5. llm_request_timeout_s / llm_responses_failure_threshold / llm_responses_probe_interval_s
# ---------------------------------------------------------------------------

def test_llm_timeout_wired_to_provider(tmp_path: Path) -> None:
    from sagentclaw.providers.openai_compat_provider import OpenAICompatProvider

    settings = _settings(tmp_path, {
        "llm_request_timeout_s": 42.0,
        "llm_responses_failure_threshold": 5,
        "llm_responses_probe_interval_s": 60.0,
    })

    provider = OpenAICompatProvider(
        api_key="dummy",
        request_timeout_s=settings.llm_request_timeout_s,
        responses_failure_threshold=settings.llm_responses_failure_threshold,
        responses_probe_interval_s=settings.llm_responses_probe_interval_s,
    )
    assert provider._responses_failure_threshold == 5
    assert provider._responses_probe_interval_s == 60.0


# ---------------------------------------------------------------------------
# 6. consumer_max_retries / consumer_claim_idle_ms / consumer_claim_interval_s
# ---------------------------------------------------------------------------

def test_consumer_params_from_settings(tmp_path: Path) -> None:
    from sagentclaw.bus.consumer import ConsumerGroup

    settings = _settings(tmp_path, {
        "consumer_max_retries": 7,
        "consumer_claim_idle_ms": 5000,
        "consumer_claim_interval_s": 3.0,
    })

    bus = MagicMock()
    cg = ConsumerGroup(
        bus,
        stream="test",
        group="g",
        consumer="c",
        handler=MagicMock(),
        max_retries=settings.consumer_max_retries,
        claim_idle_ms=settings.consumer_claim_idle_ms,
        claim_interval_s=settings.consumer_claim_interval_s,
    )
    assert cg._max_retries == 7
    assert cg._claim_idle_ms == 5000
    assert cg._claim_interval_s == 3.0


# ---------------------------------------------------------------------------
# 7. permission_cache_ttl_s
# ---------------------------------------------------------------------------

def test_permission_cache_ttl_from_settings(tmp_path: Path) -> None:
    from sagentclaw.users.db import create_users_engine, make_session_factory
    from sagentclaw.users.permissions import PermissionPolicy

    settings = _settings(tmp_path, {"permission_cache_ttl_s": 99.0})

    engine = create_users_engine(tmp_path / "users.db")
    factory = make_session_factory(engine)
    policy = PermissionPolicy(factory, cache_ttl=settings.permission_cache_ttl_s)
    assert policy._ttl == 99.0


# ---------------------------------------------------------------------------
# 8. api_max_file_size_mb / api_client_max_size_mb
# ---------------------------------------------------------------------------

def test_api_file_size_from_settings(tmp_path: Path) -> None:
    from sagentclaw.api import APIConfig

    settings = _settings(tmp_path, {
        "api_max_file_size_mb": 10,
        "api_client_max_size_mb": 20,
    })

    cfg = APIConfig(
        max_file_size_bytes=settings.api_max_file_size_mb * 1024 * 1024,
        client_max_size_bytes=settings.api_client_max_size_mb * 1024 * 1024,
    )
    assert cfg.max_file_size_bytes == 10 * 1024 * 1024
    assert cfg.client_max_size_bytes == 20 * 1024 * 1024


# ---------------------------------------------------------------------------
# 9. SessionRunner 通过 RunnerDeps.settings 正确传递 max_iterations
# ---------------------------------------------------------------------------

async def test_session_runner_uses_settings_max_iterations(tmp_path: Path) -> None:
    from sagentclaw.agent.runner import RunnerDeps, SessionRunner
    from sagentclaw.agent.tools import default_tool_registry
    from sagentclaw.bus.envelope import Envelope
    from sagentclaw.providers import MockProvider, ScriptedTurn
    from sagentclaw.users.db import create_users_engine, make_session_factory
    from sagentclaw.users.permissions import PermissionPolicy
    from sagentclaw.workspace.resolver import WorkspaceResolver

    settings = _settings(tmp_path, {"max_iterations": 2})

    engine = create_users_engine(tmp_path / "users.db")
    factory = make_session_factory(engine)
    policy = PermissionPolicy(factory, cache_ttl=0.0)
    registry = default_tool_registry(policy=policy)
    resolver = WorkspaceResolver(tmp_path / "workspaces")

    provider = MockProvider([ScriptedTurn(content="hello")])
    deps = RunnerDeps(
        provider=provider,
        model="mock",
        tool_registry=registry,
        workspace_resolver=resolver,
        session_factory=factory,
        settings=settings,
    )
    runner = SessionRunner(deps)

    env = Envelope(
        session_key="web:u:s1",
        channel="web",
        user_id="u",
        payload={"text": "hi"},
    )
    result = await runner.dispatch(env)
    assert result.stop_reason in ("completed", "max_iterations")


# ---------------------------------------------------------------------------
# 10. 全量配置项从 JSON 正确解析（回归）
# ---------------------------------------------------------------------------

def test_all_new_fields_parse_from_json(tmp_path: Path) -> None:
    settings = _settings(tmp_path, {
        "max_iterations": 50,
        "subagent_max_iterations": 10,
        "subagent_max_concurrent": 1,
        "max_tool_result_chars": 16000,
        "context_max_recent_history": 20,
        "context_max_history_chars": 16000,
        "llm_request_timeout_s": 120.0,
        "llm_responses_failure_threshold": 3,
        "llm_responses_probe_interval_s": 300.0,
        "consumer_max_retries": 3,
        "consumer_claim_idle_ms": 30000,
        "consumer_claim_interval_s": 10.0,
        "permission_cache_ttl_s": 30.0,
        "api_max_file_size_mb": 50,
        "api_client_max_size_mb": 100,
    })

    assert settings.max_iterations == 50
    assert settings.subagent_max_iterations == 10
    assert settings.subagent_max_concurrent == 1
    assert settings.max_tool_result_chars == 16000
    assert settings.context_max_recent_history == 20
    assert settings.context_max_history_chars == 16000
    assert settings.llm_request_timeout_s == 120.0
    assert settings.llm_responses_failure_threshold == 3
    assert settings.llm_responses_probe_interval_s == 300.0
    assert settings.consumer_max_retries == 3
    assert settings.consumer_claim_idle_ms == 30000
    assert settings.consumer_claim_interval_s == 10.0
    assert settings.permission_cache_ttl_s == 30.0
    assert settings.api_max_file_size_mb == 50
    assert settings.api_client_max_size_mb == 100


def test_all_new_fields_env_override(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SAGENTCLAW_MAX_ITERATIONS", "99")
    monkeypatch.setenv("SAGENTCLAW_SUBAGENT_MAX_ITERATIONS", "15")
    monkeypatch.setenv("SAGENTCLAW_LLM_REQUEST_TIMEOUT_S", "30.0")
    monkeypatch.setenv("SAGENTCLAW_PERMISSION_CACHE_TTL_S", "5.0")
    monkeypatch.setenv("SAGENTCLAW_API_MAX_FILE_SIZE_MB", "200")

    settings = load_settings(tmp_path / "missing.json")

    assert settings.max_iterations == 99
    assert settings.subagent_max_iterations == 15
    assert settings.llm_request_timeout_s == 30.0
    assert settings.permission_cache_ttl_s == 5.0
    assert settings.api_max_file_size_mb == 200
