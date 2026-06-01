"""Tests for EventBus and orchestrator event publishing."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from sagentclaw.agent.orchestrator.event_bus import EventBus, OrchestratorEvent
from sagentclaw.agent.subagent import SubagentManager
from sagentclaw.agent.tools import ToolContext, default_tool_registry
from sagentclaw.agent.tools.collect import CollectTool
from sagentclaw.providers import MockProvider, ScriptedTurn


# ===========================================================================
# EventBus
# ===========================================================================

class TestEventBus:
    async def test_subscribe_and_publish(self):
        bus = EventBus()
        queue = await bus.subscribe("session-1")

        await bus.publish("session-1", OrchestratorEvent(type="subagent_status", data={"agent_id": "a1", "status": "running"}))

        event = await asyncio.wait_for(queue.get(), timeout=1.0)
        assert event.type == "subagent_status"
        assert event.data["agent_id"] == "a1"

    async def test_publish_only_delivers_to_subscribed_session(self):
        bus = EventBus()
        q1 = await bus.subscribe("session-1")
        q2 = await bus.subscribe("session-2")

        await bus.publish("session-1", OrchestratorEvent(type="task_tree_updated", data={"nodes": []}))

        # q1 should get the event
        event = await asyncio.wait_for(q1.get(), timeout=1.0)
        assert event.type == "task_tree_updated"

        # q2 should NOT get the event (different session)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(q2.get(), timeout=0.2)

    async def test_unsubscribe_removes_queue(self):
        bus = EventBus()
        queue = await bus.subscribe("session-1")
        await bus.unsubscribe("session-1", queue)

        await bus.publish("session-1", OrchestratorEvent(type="subagent_status", data={}))

        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(queue.get(), timeout=0.2)

    async def test_cleanup_session_removes_all_subscribers(self):
        bus = EventBus()
        q1 = await bus.subscribe("session-1")
        q2 = await bus.subscribe("session-1")

        await bus.cleanup_session("session-1")

        await bus.publish("session-1", OrchestratorEvent(type="subagent_status", data={}))

        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(q1.get(), timeout=0.2)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(q2.get(), timeout=0.2)

    async def test_multiple_subscribers_same_session_all_get_events(self):
        bus = EventBus()
        q1 = await bus.subscribe("session-1")
        q2 = await bus.subscribe("session-1")

        await bus.publish("session-1", OrchestratorEvent(type="orchestrator_completed", data={"summary": "done"}))

        e1 = await asyncio.wait_for(q1.get(), timeout=1.0)
        e2 = await asyncio.wait_for(q2.get(), timeout=1.0)
        assert e1.type == "orchestrator_completed"
        assert e2.type == "orchestrator_completed"

    async def test_concurrent_publish_safety(self):
        """Multiple concurrent publishes should not lose events."""
        bus = EventBus()
        queue = await bus.subscribe("session-1")

        async def publish_many(n: int):
            for i in range(n):
                await bus.publish("session-1", OrchestratorEvent(type="subagent_status", data={"idx": i}))

        await asyncio.gather(*(publish_many(10) for _ in range(5)))

        received = 0
        while True:
            try:
                await asyncio.wait_for(queue.get(), timeout=0.5)
                received += 1
            except asyncio.TimeoutError:
                break

        assert received == 50, f"Expected 50 events, got {received}"


# ===========================================================================
# SubagentManager event publishing
# ===========================================================================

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


class TestSubagentManagerEvents:
    async def test_spawn_publishes_subagent_status(self, tool_ctx: ToolContext, registry):
        """spawn() publishes a subagent_status event to EventBus.

        The subagent may complete instantly (MockProvider), so we accept
        either ``running`` or ``completed`` as the first event status.
        """
        bus = EventBus()
        queue = await bus.subscribe("sess")

        provider = MockProvider([ScriptedTurn(content="Done.")])
        manager = SubagentManager(provider, model="mock", tool_registry=registry, event_bus=bus)
        await manager.spawn(task="Test task", label="test", parent_context=tool_ctx)

        event = await asyncio.wait_for(queue.get(), timeout=2.0)
        assert event.type == "subagent_status"
        assert event.data["status"] in ("running", "completed")

    async def test_spawn_publishes_task_tree_updated(self, tool_ctx: ToolContext, registry):
        """spawn() publishes subagent_status events only.
        task_tree_updated is now emitted exclusively by the Orchestrator to avoid
        duplicate events with inconsistent status field formats.
        """
        bus = EventBus()
        queue = await bus.subscribe("sess")

        provider = MockProvider([ScriptedTurn(content="Done.")])
        manager = SubagentManager(provider, model="mock", tool_registry=registry, event_bus=bus)
        await manager.spawn(task="Simple task", label="task-1", parent_context=tool_ctx)

        # Wait for the running event (published before background task starts)
        ev = await asyncio.wait_for(queue.get(), timeout=2.0)
        assert ev.type == "subagent_status"
        assert ev.data["status"] == "running"
        assert ev.data["name"] == "task-1"

        # No task_tree_updated should arrive from SubagentManager
        try:
            extra = await asyncio.wait_for(queue.get(), timeout=0.3)
            # If something arrives it must be subagent_status (completion), not task_tree_updated
            assert extra.type == "subagent_status", (
                f"SubagentManager should not emit task_tree_updated, got {extra.type}"
            )
        except asyncio.TimeoutError:
            pass  # nothing else arrived — correct

    async def test_subagent_completion_publishes_completed_event(self, tool_ctx: ToolContext, registry):
        """When a subagent finishes, a 'completed' event is published."""
        bus = EventBus()
        queue = await bus.subscribe("sess")

        provider = MockProvider([ScriptedTurn(content="Result ready.")])
        manager = SubagentManager(provider, model="mock", tool_registry=registry, event_bus=bus)
        await manager.spawn(task="Quick task", label="quick", parent_context=tool_ctx)

        # Wait for completion events
        completed = []
        for _ in range(10):
            ev = await asyncio.wait_for(queue.get(), timeout=5.0)
            if ev.type == "subagent_status" and ev.data.get("status") == "completed":
                completed.append(ev)
                break
            if ev.type == "task_tree_updated":
                # Check nodes for completed status
                for node in ev.data.get("nodes", []):
                    if node["status"] == "done":
                        completed.append(ev)

        assert len(completed) >= 1, "Subagent should have published a completed event"

    async def test_subagent_failure_publishes_error_event(self, tool_ctx: ToolContext, registry):
        """When a subagent fails, an 'error' event is published."""
        bus = EventBus()
        queue = await bus.subscribe("sess")

        from sagentclaw.providers import LLMProvider

        class FailingProvider(LLMProvider):
            def get_default_model(self):
                return "fail-mock"

            async def chat(self, *, model, messages, tools=None, **kw):
                raise RuntimeError("LLM crash")

            async def chat_stream(self, *, model, messages, tools=None, on_content_delta=None, **kw):
                raise RuntimeError("LLM crash")

        manager = SubagentManager(FailingProvider(), model="mock", tool_registry=registry, event_bus=bus)
        await manager.spawn(task="Will fail", label="failing", parent_context=tool_ctx)

        error_found = False
        for _ in range(10):
            ev = await asyncio.wait_for(queue.get(), timeout=5.0)
            if ev.type == "subagent_status" and ev.data.get("status") == "error":
                error_found = True
                break

        assert error_found, "Failed subagent should publish error event"

    async def test_extract_session_id(self):
        """_extract_session_id correctly parses session keys."""
        mgr = SubagentManager.__new__(SubagentManager)

        assert mgr._extract_session_id("api:liujinlong:abc123::sub::xyz") == "abc123"
        assert mgr._extract_session_id("api:liujinlong:abc123") == "abc123"
        assert mgr._extract_session_id("simple-id") == "simple-id"
        assert mgr._extract_session_id("a:b:c:d") == "d"


# ===========================================================================
# CollectTool
# ===========================================================================

class TestCollectTool:
    async def test_collect_returns_results(self, tool_ctx: ToolContext, registry):
        """collect() returns results from completed subagents."""
        bus = EventBus()
        provider = MockProvider([ScriptedTurn(content="42 is the answer.")])
        manager = SubagentManager(provider, model="mock", tool_registry=registry, event_bus=bus)

        # Spawn and wait for completion
        spawn_result = await manager.spawn(task="Compute answer", label="compute", parent_context=tool_ctx)
        task_id = spawn_result.split("task_id=")[1].split(",")[0].strip()

        # Wait for subagent to finish
        for _ in range(50):
            if manager.get_running_count() == 0:
                break
            await asyncio.sleep(0.05)

        # Collect results
        collect_tool = CollectTool(manager)
        result = await collect_tool.execute(task_ids=task_id)

        assert "subagent" in result
        assert "completed" in result or "42" in result

    async def test_collect_waits_for_running_subagents(self, tool_ctx: ToolContext, registry):
        """collect() blocks until subagents complete and returns their results."""
        bus = EventBus()
        provider = MockProvider([ScriptedTurn(content="Task result data.")])
        manager = SubagentManager(provider, model="mock", tool_registry=registry, event_bus=bus)

        spawn_result = await manager.spawn(task="Slow task", label="slow", parent_context=tool_ctx)
        task_id = spawn_result.split("task_id=")[1].split(",")[0].strip()

        # Collect should block until the subagent finishes
        collect_tool = CollectTool(manager)
        result = await asyncio.wait_for(
            collect_tool.execute(task_ids=task_id),
            timeout=10.0,
        )

        assert "Task result data" in result or "completed" in result

    async def test_collect_multiple_subagents(self, tool_ctx: ToolContext, registry):
        """collect() returns results from multiple subagents."""
        bus = EventBus()
        turns = [ScriptedTurn(content=f"Result-{i}") for i in range(10)]
        provider = MockProvider(turns)
        manager = SubagentManager(provider, model="mock", tool_registry=registry, event_bus=bus)

        task_ids = []
        for i in range(3):
            r = await manager.spawn(task=f"Task {i}", label=f"t{i}", parent_context=tool_ctx)
            tid = r.split("task_id=")[1].split(",")[0].strip()
            task_ids.append(tid)

        collect_tool = CollectTool(manager)
        result = await asyncio.wait_for(
            collect_tool.execute(task_ids=",".join(task_ids)),
            timeout=15.0,
        )

        # Should have results for all 3
        for tid in task_ids:
            assert tid in result

    async def test_collect_empty_task_ids(self):
        """collect() returns error for empty task_ids."""
        manager = SubagentManager.__new__(SubagentManager)
        collect_tool = CollectTool(manager)  # type: ignore[arg-type]
        result = await collect_tool.execute(task_ids="")
        assert "Error" in result

    async def test_collect_results_handles_timeout_gracefully(self):
        """collect_results() returns partial results when a subagent times out."""
        from sagentclaw.providers import MockProvider

        manager = SubagentManager.__new__(SubagentManager)
        manager._event_bus = None
        manager._task_statuses = {}
        manager._running_tasks = {}
        manager._task_session_keys = {}
        manager._task_results = {}
        manager._task_completed_events = {}

        # Subagent never completes — no completion event set
        manager._task_completed_events["slow-tid"] = asyncio.Event()
        manager._task_results["fast-tid"] = {"status": "completed", "content": "Fast result", "error": ""}
        manager._task_completed_events["fast-tid"] = asyncio.Event()
        manager._task_completed_events["fast-tid"].set()

        # Only 1 second timeout for the slow task
        results = await manager.collect_results(["fast-tid", "slow-tid"], timeout=1.0)

        assert results["fast-tid"]["status"] == "completed"
        assert results["fast-tid"]["content"] == "Fast result"
        assert results["slow-tid"]["status"] == "not_found"
