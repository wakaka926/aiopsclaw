"""Tests for the SAgentClaw SDK."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sagentclaw.agent.hook import AgentHook, AgentHookContext
from sagentclaw.agent.tools.base import Tool, tool_parameters
from sagentclaw.agent.tools.schema import StringSchema, tool_parameters_schema
from sagentclaw.providers import MockProvider, ScriptedTurn, ToolCallRequest
from sagentclaw.sdk import RunResult, SAgent


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return ws


@pytest.fixture
def agent(workspace: Path) -> SAgent:
    provider = MockProvider([ScriptedTurn(content="Hello from SDK.")])
    return SAgent(
        provider,
        model="mock",
        workspace=workspace,
        user_id="test",
    )


# ── basic run ──────────────────────────────────────────────────────────────

async def test_run_returns_result(agent: SAgent) -> None:
    result = await agent.run("Say hello")
    assert isinstance(result, RunResult)
    assert result.content == "Hello from SDK."
    assert result.stop_reason == "completed"


async def test_run_stream_returns_result(workspace: Path) -> None:
    provider = MockProvider([ScriptedTurn(content="Streamed.")])
    agent = SAgent(provider, model="mock", workspace=workspace)
    chunks: list[str] = []

    async def on_chunk(delta: str) -> None:
        chunks.append(delta)

    result = await agent.run_stream("Say something", on_chunk=on_chunk)
    assert result.content == "Streamed."


# ── tool use ───────────────────────────────────────────────────────────────

async def test_run_tracks_tools_used(workspace: Path) -> None:
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(id="t1", name="exec", arguments={"command": "echo hi"})],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="Done."),
    ])
    agent = SAgent(provider, model="mock", workspace=workspace, user_id="test")
    result = await agent.run("Run a command")
    assert "exec" in result.tools_used


# ── custom tool ────────────────────────────────────────────────────────────

@tool_parameters(tool_parameters_schema(
    name=StringSchema("Name to greet"),
    required=["name"],
))
class GreetTool(Tool):
    @property
    def name(self) -> str:
        return "greet"

    @property
    def description(self) -> str:
        return "Greet someone by name"

    async def execute(self, name: str, **_: Any) -> str:
        return f"Hello, {name}!"


async def test_with_tool_adds_custom_tool(workspace: Path) -> None:
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(id="t1", name="greet", arguments={"name": "Alice"})],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="I greeted Alice."),
    ])
    agent = SAgent(provider, model="mock", workspace=workspace).with_tool(GreetTool())
    result = await agent.run("Greet Alice")
    assert "greet" in result.tools_used
    assert result.content == "I greeted Alice."


# ── builder methods ────────────────────────────────────────────────────────

async def test_with_workspace_changes_workspace(workspace: Path, tmp_path: Path) -> None:
    new_ws = tmp_path / "new_workspace"
    provider = MockProvider([ScriptedTurn(content="ok")])
    agent = SAgent(provider, model="mock", workspace=workspace)
    new_agent = agent.with_workspace(new_ws)
    assert new_agent._workspace == new_ws.resolve()
    assert agent._workspace == workspace  # original unchanged


async def test_with_model_changes_model(workspace: Path) -> None:
    provider = MockProvider([ScriptedTurn(content="ok")])
    agent = SAgent(provider, model="mock", workspace=workspace)
    new_agent = agent.with_model("gpt-4o")
    assert new_agent._model == "gpt-4o"
    assert agent._model == "mock"


async def test_with_user_changes_user(workspace: Path) -> None:
    provider = MockProvider([ScriptedTurn(content="ok")])
    agent = SAgent(provider, model="mock", workspace=workspace, user_id="alice")
    new_agent = agent.with_user("bob")
    assert new_agent._user_id == "bob"
    assert agent._user_id == "alice"


# ── hooks ──────────────────────────────────────────────────────────────────

async def test_hook_called_on_run(workspace: Path) -> None:
    provider = MockProvider([ScriptedTurn(content="Hook test.")])

    iterations: list[int] = []

    class CountHook(AgentHook):
        async def after_iteration(self, ctx: AgentHookContext) -> None:
            iterations.append(ctx.iteration)

    agent = SAgent(provider, model="mock", workspace=workspace)
    result = await agent.run("Test hooks", hooks=[CountHook()])
    assert result.content == "Hook test."
    assert len(iterations) == 1


async def test_finalize_content_hook(workspace: Path) -> None:
    provider = MockProvider([ScriptedTurn(content="raw content")])

    class UpperHook(AgentHook):
        def finalize_content(self, ctx: AgentHookContext, content: str | None) -> str:
            return (content or "").upper()

    agent = SAgent(provider, model="mock", workspace=workspace)
    result = await agent.run("Test finalize", hooks=[UpperHook()])
    assert result.content == "RAW CONTENT"


# ── system prompt override ─────────────────────────────────────────────────

async def test_run_with_system_prompt(workspace: Path) -> None:
    provider = MockProvider([ScriptedTurn(content="Custom system.")])
    agent = SAgent(provider, model="mock", workspace=workspace)
    result = await agent.run("Hello", system_prompt="You are a custom assistant.")
    assert result.content == "Custom system."


# ── from_provider factory ──────────────────────────────────────────────────

async def test_from_provider(workspace: Path) -> None:
    provider = MockProvider([ScriptedTurn(content="From provider.")])
    agent = SAgent.from_provider(provider, model="mock", workspace=workspace)
    result = await agent.run("Hello")
    assert result.content == "From provider."
