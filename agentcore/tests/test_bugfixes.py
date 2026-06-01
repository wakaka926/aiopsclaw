"""Tests verifying all bug fixes in the multi-agent implementation.

Bug list:
  1. state.py add_fact: sort order was reversed, dropping high-confidence facts
  2. subagent.py collect_results: race condition when task completes before collect is called
  3. orchestrator.py _dispatch_loop: in-flight tasks not cleaned up on failure
  5. subagent.py: dead sync wrapper _publish_subagent_event removed
  7. event_bus.py cleanup_session: missing lock on shared dict
  9. runner.py: import uuid moved to module level
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from sagentclaw.agent.orchestrator.event_bus import EventBus, OrchestratorEvent
from sagentclaw.agent.orchestrator.state import CurrentUnderstanding


# ===========================================================================
# Bug 1 — state.py: add_fact prunes low-confidence, keeps high-confidence
# ===========================================================================

class TestAddFactPruning:
    def test_high_confidence_facts_survive_pruning(self):
        """When facts exceed MAX_FACTS, low-confidence ones are dropped first."""
        u = CurrentUnderstanding()
        limit = CurrentUnderstanding._MAX_FACTS

        # Fill with low-confidence facts
        for i in range(limit):
            u.add_fact(f"low-fact-{i}", "agent-A", confidence="low")

        # Add one high-confidence fact that should survive
        u.add_fact("high-confidence-keeper", "agent-B", confidence="high")

        assert len(u.facts) == limit
        contents = [f.content for f in u.facts]
        assert "high-confidence-keeper" in contents, (
            "High-confidence fact was pruned — sort order is still wrong"
        )

    def test_low_confidence_facts_are_dropped_first(self):
        """Low-confidence facts are the first to be evicted."""
        u = CurrentUnderstanding()
        limit = CurrentUnderstanding._MAX_FACTS

        # Fill exactly to limit with medium confidence
        for i in range(limit):
            u.add_fact(f"medium-{i}", "agent-A", confidence="medium")

        # Add a low-confidence fact — it should be evicted immediately
        u.add_fact("low-should-go", "agent-A", confidence="low")

        assert len(u.facts) == limit
        contents = [f.content for f in u.facts]
        assert "low-should-go" not in contents, (
            "Low-confidence fact survived when it should have been pruned"
        )

    def test_mixed_confidence_order_preserved_correctly(self):
        """After pruning, remaining facts are all higher-confidence than dropped ones."""
        u = CurrentUnderstanding()
        limit = CurrentUnderstanding._MAX_FACTS

        # Add limit/2 high + limit/2 low, then one more to trigger pruning
        half = limit // 2
        for i in range(half):
            u.add_fact(f"high-{i}", "agent-A", confidence="high")
        for i in range(half):
            u.add_fact(f"low-{i}", "agent-A", confidence="low")

        # This triggers pruning — one low-confidence should be dropped
        u.add_fact("trigger", "agent-A", confidence="medium")

        assert len(u.facts) == limit
        confidences = [f.confidence for f in u.facts]
        # All high-confidence facts must still be present
        high_count = confidences.count("high")
        assert high_count == half


# ===========================================================================
# Bug 2 — subagent.py: collect_results race condition
# ===========================================================================

class TestCollectResultsRace:
    async def test_collect_after_task_already_completed(self, tmp_path: Path):
        """collect_results must return immediately when task finished before collect is called."""
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.agent.tools import ToolContext, default_tool_registry
        from sagentclaw.providers import MockProvider, ScriptedTurn

        workspace = tmp_path / "ws"
        workspace.mkdir()
        provider = MockProvider([ScriptedTurn(content="done")])
        registry = default_tool_registry(policy=None)
        manager = SubagentManager(provider, model="mock", tool_registry=registry)

        tool_ctx = ToolContext(
            workspace=workspace,
            user_id="u1",
            session_key="test:u1:s1",
            restrict_to_workspace=True,
        )

        # Spawn and wait for completion before calling collect
        await manager.spawn(task="quick task", label="quick", parent_context=tool_ctx)
        for _ in range(100):
            if manager.get_running_count() == 0:
                break
            await asyncio.sleep(0.05)

        task_id = next(iter(manager._task_statuses))
        assert task_id in manager._task_results, "Task should be in _task_results before collect"

        # collect_results must NOT hang — use a short timeout to detect the bug
        results = await asyncio.wait_for(
            manager.collect_results([task_id], timeout=5.0),
            timeout=2.0,
        )
        assert results[task_id]["status"] in ("completed", "error", "cancelled")

    async def test_collect_before_task_completes(self, tmp_path: Path):
        """collect_results waits correctly when called before the task finishes."""
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.agent.tools import ToolContext, default_tool_registry
        from sagentclaw.providers import LLMProvider, LLMResponse

        workspace = tmp_path / "ws2"
        workspace.mkdir()

        class DelayedProvider(LLMProvider):
            def get_default_model(self) -> str:
                return "delayed"

            async def chat(self, *, model, messages, tools=None, **kw):
                await asyncio.sleep(0.1)
                return LLMResponse(content="delayed result", finish_reason="stop")

            async def chat_stream(self, *, model, messages, tools=None,
                                  on_content_delta=None, **kw):
                await asyncio.sleep(0.1)
                return LLMResponse(content="delayed result", finish_reason="stop")

        registry = default_tool_registry(policy=None)
        manager = SubagentManager(DelayedProvider(), model="delayed", tool_registry=registry)
        tool_ctx = ToolContext(
            workspace=workspace,
            user_id="u2",
            session_key="test:u2:s2",
            restrict_to_workspace=True,
        )

        await manager.spawn(task="slow task", label="slow", parent_context=tool_ctx)
        task_id = next(iter(manager._task_statuses))

        # Call collect while task is still running
        results = await asyncio.wait_for(
            manager.collect_results([task_id], timeout=10.0),
            timeout=5.0,
        )
        assert results[task_id]["status"] in ("completed", "error", "cancelled")

    async def test_collect_unknown_task_returns_not_found(self, tmp_path: Path):
        """collect_results with an unknown task_id returns not_found after timeout."""
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.agent.tools import default_tool_registry
        from sagentclaw.providers import MockProvider, ScriptedTurn

        registry = default_tool_registry(policy=None)
        manager = SubagentManager(
            MockProvider([ScriptedTurn(content="x")]),
            model="mock",
            tool_registry=registry,
        )

        results = await asyncio.wait_for(
            manager.collect_results(["nonexistent-id"], timeout=0.1),
            timeout=1.0,
        )
        assert results["nonexistent-id"]["status"] == "not_found"


# ===========================================================================
# Bug 3 — orchestrator.py: in-flight tasks cleaned up on failure
# ===========================================================================

class TestOrchestratorFailureCleanup:
    async def test_in_flight_cleared_after_failure(self, tmp_path: Path):
        """When a task fails, _scheduler._in_flight must be empty after dispatch_loop exits."""
        from sagentclaw.agent.orchestrator.orchestrator import Orchestrator, OrchestratorDeps
        from sagentclaw.agent.orchestrator.state import OrchestratorState
        from sagentclaw.agent.orchestrator.task_tree import TaskTree
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.agent.tools import ToolContext, default_tool_registry
        from sagentclaw.providers import LLMProvider, LLMResponse

        workspace = tmp_path / "ws"
        workspace.mkdir()

        class FailingProvider(LLMProvider):
            def get_default_model(self) -> str:
                return "fail"

            async def chat(self, *, model, messages, tools=None, **kw):
                raise RuntimeError("LLM down")

            async def chat_with_retry(self, **kw):
                return await self.chat(**kw)

            async def chat_stream(self, *, model, messages, tools=None,
                                  on_content_delta=None, **kw):
                raise RuntimeError("LLM down")

        registry = default_tool_registry(policy=None)
        tool_ctx = ToolContext(
            workspace=workspace,
            user_id="u",
            session_key="test:u:s",
            restrict_to_workspace=True,
        )
        subagent_manager = SubagentManager(FailingProvider(), model="fail", tool_registry=registry)

        tree = TaskTree()
        tree.add("will-fail")

        state = OrchestratorState(task_id="orch-fail", goal="failure cleanup test")
        deps = OrchestratorDeps(
            provider=FailingProvider(),
            model="fail",
            subagent_manager=subagent_manager,
            tool_context=tool_ctx,
            max_concurrent=10,
        )

        orch = Orchestrator(deps, state, tree)
        await orch.run()

        assert tree.has_failures()
        # After run(), _in_flight must be empty — no leaked task IDs
        assert len(orch._scheduler._in_flight) == 0, (
            f"_in_flight not cleared after failure: {orch._scheduler._in_flight}"
        )


# ===========================================================================
# Bug 7 — event_bus.py: cleanup_session is now async and uses lock
# ===========================================================================

class TestEventBusCleanup:
    async def test_cleanup_session_removes_subscribers(self):
        bus = EventBus()
        q = await bus.subscribe("sess-1")
        assert "sess-1" in bus._subscribers

        await bus.cleanup_session("sess-1")
        assert "sess-1" not in bus._subscribers

    async def test_cleanup_session_concurrent_with_publish(self):
        """cleanup_session must not race with concurrent publish calls."""
        bus = EventBus()
        q = await bus.subscribe("sess-2")

        async def _publish_loop():
            for _ in range(20):
                await bus.publish("sess-2", OrchestratorEvent(type="subagent_status", data={}))
                await asyncio.sleep(0)

        async def _cleanup():
            await asyncio.sleep(0)
            await bus.cleanup_session("sess-2")

        # Run both concurrently — should not raise
        await asyncio.gather(_publish_loop(), _cleanup())
        assert "sess-2" not in bus._subscribers

    async def test_cleanup_nonexistent_session_is_noop(self):
        bus = EventBus()
        # Should not raise
        await bus.cleanup_session("does-not-exist")

    async def test_subscribe_after_cleanup_works(self):
        bus = EventBus()
        q1 = await bus.subscribe("sess-3")
        await bus.cleanup_session("sess-3")

        # Re-subscribe after cleanup
        q2 = await bus.subscribe("sess-3")
        await bus.publish("sess-3", OrchestratorEvent(type="subagent_status", data={"x": 1}))
        event = q2.get_nowait()
        assert event.data["x"] == 1
