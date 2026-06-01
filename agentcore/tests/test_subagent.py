"""Tests for SubagentManager and SpawnTool."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from sagentclaw.agent.subagent import SubagentManager, SubagentRequest
from sagentclaw.agent.tools import ToolContext, default_tool_registry
from sagentclaw.agent.tools.spawn import SpawnTool
from sagentclaw.providers import MockProvider, ScriptedTurn


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return ws


@pytest.fixture
def tool_ctx(workspace: Path) -> ToolContext:
    return ToolContext(
        workspace=workspace,
        user_id="testuser",
        session_key="test:testuser:sess",
        restrict_to_workspace=True,
    )


@pytest.fixture
def registry():
    return default_tool_registry(policy=None)


async def test_spawn_returns_immediately(tool_ctx: ToolContext, registry) -> None:
    """spawn() returns a status string without waiting for the child to finish."""
    provider = MockProvider([ScriptedTurn(content="Task completed.")])
    manager = SubagentManager(provider, model="mock", tool_registry=registry)

    result = await manager.spawn(
        task="Calculate 2 + 2",
        label="math test",
        parent_context=tool_ctx,
    )

    assert "Subagent spawned" in result
    assert "math test" in result


async def test_spawn_tracks_status(tool_ctx: ToolContext, registry) -> None:
    """_task_statuses is populated and reaches completed phase."""
    provider = MockProvider([ScriptedTurn(content="Done.")])
    manager = SubagentManager(provider, model="mock", tool_registry=registry)

    await manager.spawn(task="Simple task", label="my label", parent_context=tool_ctx)

    # Wait for background task to finish
    for _ in range(100):
        if manager.get_running_count() == 0:
            break
        await asyncio.sleep(0.05)

    assert len(manager._task_statuses) == 1
    status = list(manager._task_statuses.values())[0]
    assert status.label == "my label"
    assert status.task_description == "Simple task"
    assert status.phase in ("completed", "error")


async def test_spawn_tool_execute(tool_ctx: ToolContext, registry) -> None:
    """SpawnTool.execute() delegates to SubagentManager.spawn()."""
    provider = MockProvider([ScriptedTurn(content="Done.")])
    manager = SubagentManager(provider, model="mock", tool_registry=registry)
    spawn_tool = SpawnTool(manager)
    spawn_tool.set_context(channel="test", chat_id="testuser")

    result = await spawn_tool.execute(task="Do something", label="useful task")

    assert "Subagent spawned" in result
    assert "useful task" in result


async def test_spawn_request_awaits_result(tool_ctx: ToolContext, registry) -> None:
    """spawn_request() awaits the child and returns AgentRunResult."""
    provider = MockProvider([ScriptedTurn(content="The answer is 42.")])
    manager = SubagentManager(provider, model="mock", tool_registry=registry)

    result = await manager.spawn_request(
        SubagentRequest(
            system_prompt="You are a calculator.",
            user_message="What is 20 + 22?",
            max_iterations=3,
        ),
        parent_context=tool_ctx,
    )

    assert result.final_content is not None
    assert "42" in result.final_content
    assert result.stop_reason == "completed"


async def test_spawn_tool_passes_parent_context(workspace: Path, registry) -> None:
    """SpawnTool must pass the parent ToolContext so the subagent uses the same workspace."""
    from sagentclaw.agent.tools import ToolContext

    parent_ctx = ToolContext(
        workspace=workspace,
        user_id="testuser",
        session_key="test:testuser:sess",
        restrict_to_workspace=True,
    )

    captured: list[ToolContext | None] = []

    provider = MockProvider([ScriptedTurn(content="Done.")])
    manager = SubagentManager(provider, model="mock", tool_registry=registry)

    original_spawn = manager.spawn

    async def capturing_spawn(**kwargs):
        captured.append(kwargs.get("parent_context"))
        return await original_spawn(**kwargs)

    manager.spawn = capturing_spawn  # type: ignore[method-assign]

    spawn_tool = SpawnTool(manager)
    spawn_tool.set_context(channel="test", chat_id="testuser")

    # Simulate the registry binding the context before calling execute
    with parent_ctx.bind():
        from sagentclaw.agent.tools import _current_tool_context
        token = _current_tool_context.set(parent_ctx)
        try:
            await spawn_tool.execute(task="Do something")
        finally:
            _current_tool_context.reset(token)

    assert len(captured) == 1
    ctx = captured[0]
    assert ctx is not None
    assert ctx.workspace == workspace
    assert ctx.user_id == "testuser"
    """SpawnTool returns an error message when concurrency limit is reached."""
    # Use a slow provider so tasks stay running
    import asyncio as _asyncio

    from sagentclaw.providers import LLMProvider, LLMResponse

    class SlowProvider(LLMProvider):
        def get_default_model(self) -> str:
            return "slow-mock"

        async def chat(self, model, messages, tools=None, **kw):
            await _asyncio.sleep(10)
            return LLMResponse(content="done", finish_reason="stop")

        async def chat_stream(self, model, messages, tools=None, on_content_delta=None, **kw):
            await _asyncio.sleep(10)
            return LLMResponse(content="done", finish_reason="stop")

    manager = SubagentManager(
        SlowProvider(),
        model="mock",
        tool_registry=registry,
        max_concurrent_subagents=1,
    )
    spawn_tool = SpawnTool(manager)
    spawn_tool.set_context(channel="test", chat_id="testuser")

    # First spawn should succeed
    r1 = await spawn_tool.execute(task="Task 1")
    assert "Subagent spawned" in r1

    # Second spawn should be rejected (limit=1, one still running)
    r2 = await spawn_tool.execute(task="Task 2")
    assert "Cannot spawn" in r2 or "limit" in r2.lower()

    # Cancel running tasks to clean up
    for t in list(manager._running_tasks.values()):
        t.cancel()
        try:
            await t
        except (_asyncio.CancelledError, Exception):
            pass


async def test_cancel_for_session_cancels_matching_subagents(tool_ctx: ToolContext, registry) -> None:
    """cancel_for_session() cancels only subagents spawned from the target session."""
    from sagentclaw.providers import LLMProvider, LLMResponse

    class SlowProvider(LLMProvider):
        def get_default_model(self) -> str:
            return "slow-mock"

        async def chat(self, *, model, messages, tools=None, **kw):
            await asyncio.sleep(10)
            return LLMResponse(content="done", finish_reason="stop")

        async def chat_stream(self, *, model, messages, tools=None, on_content_delta=None, **kw):
            await asyncio.sleep(10)
            return LLMResponse(content="done", finish_reason="stop")

    manager = SubagentManager(SlowProvider(), model="mock", tool_registry=registry)
    await manager.spawn(task="Long task", parent_context=tool_ctx)

    assert manager.get_running_count() == 1
    assert manager.cancel_for_session(tool_ctx.session_key) == 1

    for task in list(manager._running_tasks.values()):
        try:
            await task
        except asyncio.CancelledError:
            pass

    status = next(iter(manager._task_statuses.values()))
    assert status.phase == "cancelled"
    assert status.stop_reason == "cancelled"
