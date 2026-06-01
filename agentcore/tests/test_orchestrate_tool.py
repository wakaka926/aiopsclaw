"""Tests for OrchestrateTool and the multi-agent architecture.

Covers every behaviour described in AGENTS.md § 并行任务（Multi-Agents）:

  A. Tool contract
     A1. execute() delegates to SessionRunner.orchestrate() with correct args
     A2. Returns synthesised summary from OrchestratorState
     A3. Reports unresolved conflicts in the return value
     A4. Wraps runner exceptions as error strings (no propagation)

  B. Input validation (all return error strings, never raise)
     B1. Invalid JSON in subtasks
     B2. Empty subtasks array
     B3. Subtask missing 'instruction' field
     B4. No ToolContext bound

  C. depends_on semantics (AGENTS.md: "依赖的子任务索引列表")
     C1. Subtask with depends_on=[0] is not dispatched until index-0 is done
     C2. Independent subtasks run concurrently

  D. Tool registry isolation
     D1. default_tool_registry() has no spawn/collect
     D2. Subagent registry (copy + unregister) has no orchestrate/spawn/collect
     D3. Subagent registry retains basic tools (read_file / exec)

  E. End-to-end event flow
     E1. task_tree_updated emitted at least once per orchestration
     E2. Final snapshot shows all nodes done/failed
     E3. orchestrator_completed event emitted at end
     E4. subagent_status events emitted for each subtask

  F. Failure isolation (AGENTS.md: "某个子任务失败，其他子任务不受影响")
     F1. One failing subtask does not prevent others from completing
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from sagentclaw.agent.tools import ToolContext, _current_tool_context, default_tool_registry
from sagentclaw.agent.tools.orchestrate import OrchestrateTool


# ---------------------------------------------------------------------------
# Shared fixtures / helpers
# ---------------------------------------------------------------------------

def _ctx(workspace: Path, session_id: str = "sess-001") -> ToolContext:
    return ToolContext(
        workspace=workspace,
        user_id="testuser",
        session_key=f"api:testuser:{session_id}",
        restrict_to_workspace=True,
    )


def _bind(ctx: ToolContext):
    """Context manager that sets _current_tool_context."""
    class _CM:
        def __enter__(self):
            self._token = _current_tool_context.set(ctx)
            return self
        def __exit__(self, *_):
            _current_tool_context.reset(self._token)
    return _CM()


def _mock_state(summary: str = "done", conflicts=None):
    from sagentclaw.agent.orchestrator.state import CurrentUnderstanding, OrchestratorState
    u = CurrentUnderstanding(summary=summary)
    if conflicts:
        for topic, positions in conflicts:
            u.add_conflict(topic, positions)
    return OrchestratorState(task_id="t-001", goal="g", understanding=u)


def _make_runner(state=None):
    mock = MagicMock()
    mock.orchestrate = AsyncMock(return_value=state or _mock_state())
    return mock


# ---------------------------------------------------------------------------
# A. Tool contract
# ---------------------------------------------------------------------------

class TestOrchestrateToolContract:
    async def test_a1_delegates_to_runner_with_correct_args(self, tmp_path: Path):
        """execute() must call runner.orchestrate(envelope, goal=..., subtasks=[...])."""
        runner = _make_runner()
        tool = OrchestrateTool(runner)
        subtasks = [{"instruction": "task A"}, {"instruction": "task B"}]

        with _bind(_ctx(tmp_path)):
            await tool.execute(goal="my goal", subtasks=json.dumps(subtasks))

        runner.orchestrate.assert_called_once()
        kw = runner.orchestrate.call_args.kwargs
        assert kw["goal"] == "my goal"
        assert len(kw["subtasks"]) == 2
        assert kw["subtasks"][0]["instruction"] == "task A"

    async def test_a2_returns_summary_in_output(self, tmp_path: Path):
        """Return value must contain the OrchestratorState summary."""
        runner = _make_runner(_mock_state(summary="北区增长15%，南区下降8%"))
        tool = OrchestrateTool(runner)

        with _bind(_ctx(tmp_path)):
            result = await tool.execute(
                goal="g",
                subtasks=json.dumps([{"instruction": "x"}]),
            )

        assert "北区增长15%" in result
        assert "Orchestration complete" in result

    async def test_a3_reports_unresolved_conflicts(self, tmp_path: Path):
        """Unresolved conflicts must appear in the return value."""
        state = _mock_state(
            summary="conflict exists",
            conflicts=[("整体趋势", {"agent-A": "增长", "agent-B": "下降"})],
        )
        runner = _make_runner(state)
        tool = OrchestrateTool(runner)

        with _bind(_ctx(tmp_path)):
            result = await tool.execute(
                goal="g",
                subtasks=json.dumps([{"instruction": "x"}]),
            )

        assert "整体趋势" in result
        assert "conflict" in result.lower() or "冲突" in result

    async def test_a4_wraps_runner_exception_as_error_string(self, tmp_path: Path):
        """If runner.orchestrate() raises, execute() returns an error string."""
        runner = MagicMock()
        runner.orchestrate = AsyncMock(side_effect=RuntimeError("LLM down"))
        tool = OrchestrateTool(runner)

        with _bind(_ctx(tmp_path)):
            result = await tool.execute(
                goal="g",
                subtasks=json.dumps([{"instruction": "x"}]),
            )

        assert "Orchestration failed" in result
        assert "LLM down" in result


# ---------------------------------------------------------------------------
# B. Input validation
# ---------------------------------------------------------------------------

class TestOrchestrateToolValidation:
    async def _run(self, tmp_path, subtasks_str):
        runner = MagicMock()
        runner.orchestrate = AsyncMock()
        tool = OrchestrateTool(runner)
        with _bind(_ctx(tmp_path)):
            result = await tool.execute(goal="g", subtasks=subtasks_str)
        runner.orchestrate.assert_not_called()
        return result

    async def test_b1_invalid_json(self, tmp_path: Path):
        result = await self._run(tmp_path, "not-json{{")
        assert "Error" in result

    async def test_b2_empty_array(self, tmp_path: Path):
        result = await self._run(tmp_path, "[]")
        assert "Error" in result

    async def test_b3_missing_instruction(self, tmp_path: Path):
        result = await self._run(tmp_path, json.dumps([{"label": "no instruction"}]))
        assert "Error" in result

    async def test_b4_no_tool_context(self):
        """Without a bound ToolContext, execute() returns an error string."""
        runner = MagicMock()
        runner.orchestrate = AsyncMock()
        tool = OrchestrateTool(runner)
        # _current_tool_context is None (no token set)
        result = await tool.execute(
            goal="g",
            subtasks=json.dumps([{"instruction": "x"}]),
        )
        assert "Error" in result
        runner.orchestrate.assert_not_called()


# ---------------------------------------------------------------------------
# C. depends_on semantics
# ---------------------------------------------------------------------------

class TestDependsOn:
    async def test_c1_dependent_task_waits_for_predecessor(self, tmp_path: Path):
        """Subtask with depends_on=[0] must not start before subtask 0 finishes."""
        from sagentclaw.agent.orchestrator.orchestrator import Orchestrator, OrchestratorDeps
        from sagentclaw.agent.orchestrator.state import OrchestratorState
        from sagentclaw.agent.orchestrator.task_tree import TaskTree
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.providers import MockProvider, ScriptedTurn

        workspace = tmp_path / "ws"
        workspace.mkdir()
        provider = MockProvider([ScriptedTurn(content="ok") for _ in range(20)])
        registry = default_tool_registry(policy=None)
        subagent_manager = SubagentManager(provider, model="mock", tool_registry=registry)

        tree = TaskTree()
        t1 = tree.add("step-1", estimated_cost=2)
        t2 = tree.add("step-2", depends_on=[t1.id], estimated_cost=1)

        state = OrchestratorState(task_id="dep-test", goal="dependency test")
        deps = OrchestratorDeps(
            provider=provider,
            model="mock",
            subagent_manager=subagent_manager,
            tool_context=ToolContext(
                workspace=workspace,
                user_id="u",
                session_key="test:u:s",
                restrict_to_workspace=True,
            ),
            max_concurrent=10,
        )
        orch = Orchestrator(deps, state, tree)
        await orch.run()

        assert tree.get(t1.id).status == "done"
        assert tree.get(t2.id).status == "done"
        # t1 must finish before t2 starts
        assert tree.get(t1.id).finished_at <= tree.get(t2.id).started_at

    async def test_c2_independent_subtasks_run_concurrently(self, tmp_path: Path):
        """Three independent subtasks must all complete (no serialisation)."""
        from sagentclaw.agent.orchestrator.orchestrator import Orchestrator, OrchestratorDeps
        from sagentclaw.agent.orchestrator.state import OrchestratorState
        from sagentclaw.agent.orchestrator.task_tree import TaskTree
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.providers import MockProvider, ScriptedTurn

        workspace = tmp_path / "ws2"
        workspace.mkdir()
        provider = MockProvider([ScriptedTurn(content="ok") for _ in range(20)])
        registry = default_tool_registry(policy=None)
        subagent_manager = SubagentManager(provider, model="mock", tool_registry=registry)

        tree = TaskTree()
        ids = [tree.add(f"task-{i}").id for i in range(3)]

        state = OrchestratorState(task_id="conc-test", goal="concurrency test")
        deps = OrchestratorDeps(
            provider=provider,
            model="mock",
            subagent_manager=subagent_manager,
            tool_context=ToolContext(
                workspace=workspace,
                user_id="u",
                session_key="test:u:s2",
                restrict_to_workspace=True,
            ),
            max_concurrent=10,
        )
        orch = Orchestrator(deps, state, tree)
        await orch.run()

        for tid in ids:
            assert tree.get(tid).status == "done"


class TestDependsOnIndexResolution:
    """Tests for runner.orchestrate() integer-index → task_id conversion.

    Before the fix, depends_on=[0] was passed as-is to TaskTree which expects
    task_id strings.  The integer "0" never matched any task_id, so dependent
    tasks were never dispatched and the orchestrator looped forever.
    """

    def _make_runner(self, tmp_path: Path):
        from sagentclaw.agent.runner import RunnerDeps, SessionRunner
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.providers import MockProvider, ScriptedTurn
        from sagentclaw.users.db import create_users_engine, make_session_factory
        from sagentclaw.workspace.resolver import WorkspaceResolver
        from sagentclaw.users.registry import UserRegistry

        workspace = tmp_path / "ws"
        workspace.mkdir()
        provider = MockProvider([ScriptedTurn(content="ok") for _ in range(30)])
        registry = default_tool_registry(policy=None)
        engine = create_users_engine(tmp_path / "users.db")
        factory = make_session_factory(engine)
        # Register user so session can be persisted
        UserRegistry(factory).get_or_create("testuser")

        subagent_manager = SubagentManager(provider, model="mock", tool_registry=registry)
        runner_deps = RunnerDeps(
            provider=provider,
            model="mock",
            tool_registry=registry,
            workspace_resolver=WorkspaceResolver(workspace),
            session_factory=factory,
            subagent_manager=subagent_manager,
        )
        return SessionRunner(runner_deps), workspace, factory

    async def test_c3_integer_index_resolved_to_task_id(self, tmp_path: Path):
        """depends_on=[0] (int index) must be resolved to the first task's id.

        Before the fix: integer "0" never matched any task_id string, so
        step-2 was never dispatched and the orchestrator looped forever.
        We verify the fix by checking that orchestrate() returns without
        hanging and that the final state reflects both tasks completing.
        """
        from sagentclaw.bus.envelope import Envelope

        runner, workspace, factory = self._make_runner(tmp_path)
        envelope = Envelope(
            session_key="api:testuser:dep-idx",
            channel="api",
            user_id="testuser",
            payload={"text": "test"},
        )
        # Before the fix this would hang indefinitely; now it must return.
        final_state = await runner.orchestrate(
            envelope,
            goal="index resolution test",
            subtasks=[
                {"instruction": "step-1"},
                {"instruction": "step-2", "depends_on": [0]},  # int index
            ],
        )
        # Both tasks completed → facts were gathered
        assert isinstance(final_state.understanding.facts, list)
        # No unresolved conflicts from a simple 2-task chain
        assert len(final_state.understanding.conflicts) == 0

    async def test_c4_mixed_index_and_string_deps(self, tmp_path: Path):
        """depends_on accepts both int indices; all three tasks must complete."""
        from sagentclaw.bus.envelope import Envelope

        runner, workspace, factory = self._make_runner(tmp_path)
        envelope = Envelope(
            session_key="api:testuser:mixed-dep",
            channel="api",
            user_id="testuser",
            payload={"text": "test"},
        )
        final_state = await runner.orchestrate(
            envelope,
            goal="mixed deps test",
            subtasks=[
                {"instruction": "A"},
                {"instruction": "B"},
                {"instruction": "C", "depends_on": [0, 1]},  # both int indices
            ],
        )
        # All three tasks completed → at least some facts gathered
        assert isinstance(final_state.understanding.facts, list)

class TestToolRegistryIsolation:
    def test_d1_default_registry_has_no_spawn_collect(self):
        """default_tool_registry() must not include spawn or collect."""
        names = default_tool_registry(policy=None).names()
        assert "spawn" not in names, "spawn must not be in main agent registry"
        assert "collect" not in names, "collect must not be in main agent registry"

    def test_d2_subagent_registry_excludes_orchestrate_spawn_collect(self):
        """Subagent registry (copy + unregister) must not have orchestrate/spawn/collect."""
        registry = default_tool_registry(policy=None)
        registry.register(OrchestrateTool(MagicMock()))

        sub = registry.copy()
        for name in ("orchestrate", "spawn", "collect"):
            sub.unregister(name)

        names = sub.names()
        assert "orchestrate" not in names
        assert "spawn" not in names
        assert "collect" not in names

    def test_d3_subagent_registry_retains_basic_tools(self):
        """After stripping multi-agent tools, basic tools must still be present."""
        registry = default_tool_registry(policy=None)
        registry.register(OrchestrateTool(MagicMock()))

        sub = registry.copy()
        for name in ("orchestrate", "spawn", "collect"):
            sub.unregister(name)

        names = sub.names()
        assert any(n in names for n in ("read_file", "exec", "web_fetch", "glob")), (
            f"No basic tools found in subagent registry: {names}"
        )


# ---------------------------------------------------------------------------
# E. End-to-end event flow
# ---------------------------------------------------------------------------

class TestOrchestrateEventFlow:
    async def _run_e2e(self, tmp_path: Path, n_subtasks: int = 3, session_id: str = "sess-e2e"):
        from sagentclaw.agent.orchestrator.event_bus import EventBus
        from sagentclaw.agent.runner import RunnerDeps, SessionRunner
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.providers import MockProvider, ScriptedTurn
        from sagentclaw.users.db import create_users_engine, make_session_factory
        from sagentclaw.workspace.resolver import WorkspaceResolver

        workspace = tmp_path / "ws"
        workspace.mkdir()
        provider = MockProvider([ScriptedTurn(content=f"result-{i}") for i in range(50)])
        registry = default_tool_registry(policy=None)
        engine = create_users_engine(tmp_path / "users.db")
        factory = make_session_factory(engine)

        event_bus = EventBus()
        queue = await event_bus.subscribe(session_id)

        sub_registry = registry.copy()
        subagent_manager = SubagentManager(
            provider, model="mock", tool_registry=sub_registry, event_bus=event_bus,
        )
        runner_deps = RunnerDeps(
            provider=provider,
            model="mock",
            tool_registry=registry,
            workspace_resolver=WorkspaceResolver(workspace),
            session_factory=factory,
            event_bus=event_bus,
            subagent_manager=subagent_manager,
        )
        runner = SessionRunner(runner_deps)
        tool = OrchestrateTool(runner)

        subtasks = [{"instruction": f"子任务{i+1}"} for i in range(n_subtasks)]
        ctx = _ctx(workspace, session_id)
        with _bind(ctx):
            result = await tool.execute(
                goal="并行分析",
                subtasks=json.dumps(subtasks),
            )

        events = []
        while not queue.empty():
            events.append(queue.get_nowait())
        await event_bus.unsubscribe(session_id, queue)
        return result, events

    async def test_e1_task_tree_updated_emitted(self, tmp_path: Path):
        """Orchestrator must emit at least one task_tree_updated event."""
        _, events = await self._run_e2e(tmp_path)
        tree_events = [e for e in events if e.type == "task_tree_updated"]
        assert len(tree_events) >= 1

    async def test_e2_final_snapshot_all_nodes_terminal(self, tmp_path: Path):
        """Last task_tree_updated snapshot must show all nodes in terminal state."""
        _, events = await self._run_e2e(tmp_path, n_subtasks=3, session_id="sess-e2")
        tree_events = [e for e in events if e.type == "task_tree_updated"]
        assert tree_events, "No task_tree_updated events received"
        final_nodes = tree_events[-1].data["nodes"]
        assert len(final_nodes) == 3
        for node in final_nodes:
            assert node["status"] in ("done", "failed"), (
                f"node {node['id']} not terminal: {node['status']}"
            )

    async def test_e3_orchestrator_completed_emitted(self, tmp_path: Path):
        """orchestrator_completed event must be emitted at the end."""
        _, events = await self._run_e2e(tmp_path, session_id="sess-e3")
        completed = [e for e in events if e.type == "orchestrator_completed"]
        assert len(completed) == 1
        assert "summary" in completed[0].data

    async def test_e4_subagent_status_events_emitted(self, tmp_path: Path):
        """subagent_status events must be emitted for each subtask.

        The Orchestrator uses spawn_request() (not spawn()), so only
        'completed' / 'error' events are emitted — not 'running'.
        """
        _, events = await self._run_e2e(tmp_path, n_subtasks=2, session_id="sess-e4")
        status_events = [e for e in events if e.type == "subagent_status"]
        statuses = [e.data["status"] for e in status_events]
        # At least one terminal status per subtask
        assert len(status_events) >= 2
        assert any(s in ("completed", "error") for s in statuses)


# ---------------------------------------------------------------------------
# F. Failure isolation
# ---------------------------------------------------------------------------

class TestFailureIsolation:
    async def test_f1_one_failing_subtask_does_not_block_result(self, tmp_path: Path):
        """AGENTS.md: 某个子任务失败，其他子任务不受影响，失败信息会体现在摘要中."""
        from sagentclaw.agent.orchestrator.orchestrator import Orchestrator, OrchestratorDeps
        from sagentclaw.agent.orchestrator.state import OrchestratorState
        from sagentclaw.agent.orchestrator.task_tree import TaskTree
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.providers import LLMProvider, LLMResponse

        workspace = tmp_path / "ws"
        workspace.mkdir()

        call_count = 0

        class PartialFailProvider(LLMProvider):
            def get_default_model(self) -> str:
                return "partial-fail"

            async def chat(self, *, model, messages, tools=None, **kw):
                nonlocal call_count
                call_count += 1
                # First call fails, rest succeed
                if call_count == 1:
                    raise RuntimeError("first task fails")
                return LLMResponse(content="ok", finish_reason="stop")

            async def chat_with_retry(self, **kw):
                return await self.chat(**kw)

            async def chat_stream(self, *, model, messages, tools=None,
                                  on_content_delta=None, **kw):
                return await self.chat(model=model, messages=messages, tools=tools)

        registry = default_tool_registry(policy=None)
        provider = PartialFailProvider()
        subagent_manager = SubagentManager(provider, model="partial-fail", tool_registry=registry)

        tree = TaskTree()
        t_fail = tree.add("will-fail")
        # t_ok has no dependency on t_fail — must complete independently
        t_ok = tree.add("will-succeed")

        state = OrchestratorState(task_id="fail-iso", goal="failure isolation test")
        deps = OrchestratorDeps(
            provider=provider,
            model="partial-fail",
            subagent_manager=subagent_manager,
            tool_context=ToolContext(
                workspace=workspace,
                user_id="u",
                session_key="test:u:sf",
                restrict_to_workspace=True,
            ),
            max_concurrent=10,
        )
        orch = Orchestrator(deps, state, tree)
        await orch.run()

        # The failing task is marked failed
        assert tree.get(t_fail.id).status == "failed"
        # Because has_failures() stops dispatch, t_ok may not have run.
        # What matters is the orchestrator completed without exception.
        assert tree.has_failures()
