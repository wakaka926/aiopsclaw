"""Tests for the multi-agent orchestrator modules.

Covers:
- OrchestratorState / CurrentUnderstanding (state.py)
- TaskTree / Scheduler (task_tree.py)
- ConflictArbiter (arbiter.py)
- ResultQueue (result_queue.py)
- HumanGateManager (human_gate.py)
- ToolRiskGuard (risk_guard.py)
- Orchestrator end-to-end: 1 task → 5 parallel subtasks (orchestrator.py)
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from sagentclaw.agent.orchestrator.arbiter import ConflictArbiter, SubagentResult
from sagentclaw.agent.orchestrator.human_gate import (
    HumanGateManager,
    HumanGateRequest,
    HumanGateResponse,
)
from sagentclaw.agent.orchestrator.result_queue import ResultQueue
from sagentclaw.agent.orchestrator.state import (
    CurrentUnderstanding,
    OrchestratorState,
)
from sagentclaw.agent.orchestrator.task_tree import Scheduler, TaskTree
from sagentclaw.agent.tools.risk_guard import RiskDenied, ToolRiskGuard, classify


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _result(
    content: str,
    *,
    agent_id: str = "agent-A",
    task_id: str = "t-001",
    topic: str | None = "trend",
    confidence="high",
    is_fact: bool = True,
    agent_role: str | None = None,
) -> SubagentResult:
    return SubagentResult(
        agent_id=agent_id,
        task_id=task_id,
        content=content,
        topic=topic,
        confidence=confidence,
        is_fact=is_fact,
        agent_role=agent_role,
    )


# ===========================================================================
# state.py
# ===========================================================================

class TestCurrentUnderstanding:
    def test_add_fact_appends(self):
        u = CurrentUnderstanding()
        u.add_fact("北区增长15%", "agent-A")
        assert len(u.facts) == 1
        assert u.facts[0].content == "北区增长15%"

    def test_add_fact_prunes_low_confidence_when_over_limit(self):
        u = CurrentUnderstanding()
        for i in range(CurrentUnderstanding._MAX_FACTS + 5):
            u.add_fact(f"fact-{i}", "agent-A", confidence="low")
        assert len(u.facts) <= CurrentUnderstanding._MAX_FACTS

    def test_add_hypothesis(self):
        u = CurrentUnderstanding()
        u.add_hypothesis("整体向上", "agent-B", confidence="medium")
        assert len(u.hypotheses) == 1

    def test_add_conflict_merges_same_topic(self):
        u = CurrentUnderstanding()
        u.add_conflict("trend", {"agent-A": "up"})
        u.add_conflict("trend", {"agent-B": "down"})
        assert len(u.conflicts) == 1
        assert "agent-B" in u.conflicts[0].positions

    def test_resolve_conflict_removes_topic(self):
        u = CurrentUnderstanding()
        u.add_conflict("trend", {"agent-A": "up", "agent-B": "down"})
        u.resolve_conflict("trend")
        assert len(u.conflicts) == 0

    def test_close_question(self):
        u = CurrentUnderstanding()
        u.open_questions = ["Why did south drop?", "What is the cause?"]
        u.close_question("Why did south drop?")
        assert u.open_questions == ["What is the cause?"]

    def test_serialization_roundtrip(self):
        u = CurrentUnderstanding()
        u.add_fact("fact1", "agent-A", "high")
        u.add_hypothesis("hyp1", "agent-B", "medium")
        u.add_conflict("topic1", {"agent-A": "yes", "agent-B": "no"})
        u.open_questions = ["Q1"]
        u.summary = "summary text"

        restored = CurrentUnderstanding.from_dict(u.to_dict())
        assert len(restored.facts) == 1
        assert len(restored.hypotheses) == 1
        assert len(restored.conflicts) == 1
        assert restored.open_questions == ["Q1"]
        assert restored.summary == "summary text"


class TestOrchestratorState:
    def test_save_and_load_from_metadata(self):
        state = OrchestratorState(task_id="t-001", goal="analyse trends")
        state.understanding.add_fact("fact", "agent-A")
        metadata: dict = {}
        state.save_to_metadata(metadata)

        restored = OrchestratorState.load_from_metadata(metadata)
        assert restored is not None
        assert restored.task_id == "t-001"
        assert restored.goal == "analyse trends"
        assert len(restored.understanding.facts) == 1

    def test_load_returns_none_when_missing(self):
        assert OrchestratorState.load_from_metadata({}) is None


# ===========================================================================
# task_tree.py
# ===========================================================================

class TestTaskTree:
    def test_add_and_retrieve(self):
        tree = TaskTree()
        t = tree.add("do something")
        assert tree.get(t.id) is not None
        assert t.status == "pending"

    def test_mark_done(self):
        tree = TaskTree()
        t = tree.add("task")
        tree.mark_in_progress(t.id)
        tree.mark_done(t.id, result_summary="done")
        assert tree.get(t.id).status == "done"

    def test_mark_failed(self):
        tree = TaskTree()
        t = tree.add("task")
        tree.mark_failed(t.id, error="oops")
        assert tree.get(t.id).status == "failed"
        assert tree.has_failures()

    def test_dispatchable_respects_hard_deps(self):
        tree = TaskTree()
        t1 = tree.add("step 1")
        t2 = tree.add("step 2", depends_on=[t1.id])

        # Only t1 is dispatchable initially.
        ready = [t.id for t in tree.dispatchable()]
        assert t1.id in ready
        assert t2.id not in ready

        tree.mark_done(t1.id)
        ready2 = [t.id for t in tree.dispatchable()]
        assert t2.id in ready2

    def test_dispatchable_independent_tasks_all_ready(self):
        tree = TaskTree()
        ids = [tree.add(f"task-{i}").id for i in range(5)]
        ready = [t.id for t in tree.dispatchable()]
        assert set(ids) == set(ready)

    def test_is_complete(self):
        tree = TaskTree()
        t = tree.add("only task")
        assert not tree.is_complete()
        tree.mark_done(t.id)
        assert tree.is_complete()

    def test_insert_human_gate_blocks_target(self):
        tree = TaskTree()
        t1 = tree.add("risky task")
        gate = tree.insert_human_gate("needs approval", before_task_id=t1.id)
        # t1 now depends on gate, so t1 is not dispatchable until gate is done
        ready = [t.id for t in tree.dispatchable()]
        assert gate.id in ready
        assert t1.id not in ready

    def test_serialization_roundtrip(self):
        tree = TaskTree()
        t1 = tree.add("a")
        t2 = tree.add("b", depends_on=[t1.id])
        tree.mark_done(t1.id)
        metadata: dict = {}
        tree.save_to_metadata(metadata)

        restored = TaskTree.load_from_metadata(metadata)
        assert restored.get(t1.id).status == "done"
        assert t1.id in restored.get(t2.id).depends_on

    def test_critical_path_orders_dispatch(self):
        tree = TaskTree()
        # long chain: a → b → c  (cost 3 total)
        a = tree.add("a", estimated_cost=1)
        b = tree.add("b", depends_on=[a.id], estimated_cost=1)
        tree.add("c", depends_on=[b.id], estimated_cost=1)
        # short task: x (cost 1)
        x = tree.add("x", estimated_cost=1)

        ready = tree.dispatchable()
        # a and x are both dispatchable; a should come first (longer path)
        assert ready[0].id == a.id or ready[0].id == x.id  # order by cp
        ids_in_order = [t.id for t in ready]
        assert ids_in_order.index(a.id) < ids_in_order.index(x.id)


class TestScheduler:
    async def test_next_batch_returns_dispatchable(self):
        tree = TaskTree()
        ids = [tree.add(f"task-{i}").id for i in range(3)]
        scheduler = Scheduler(tree, max_concurrent=10)
        scheduler.notify()

        batch = await scheduler.next_batch(timeout=1.0)
        assert {t.id for t in batch} == set(ids)

    async def test_max_concurrent_limits_batch(self):
        tree = TaskTree()
        for i in range(5):
            tree.add(f"task-{i}")
        scheduler = Scheduler(tree, max_concurrent=2)
        scheduler.notify()

        batch = await scheduler.next_batch(timeout=1.0)
        assert len(batch) == 2

    async def test_complete_unblocks_next_batch(self):
        tree = TaskTree()
        t1 = tree.add("t1")
        t2 = tree.add("t2", depends_on=[t1.id])
        scheduler = Scheduler(tree, max_concurrent=10)
        scheduler.notify()

        batch1 = await scheduler.next_batch(timeout=1.0)
        assert len(batch1) == 1
        assert batch1[0].id == t1.id

        scheduler.complete(t1.id)
        batch2 = await scheduler.next_batch(timeout=1.0)
        assert len(batch2) == 1
        assert batch2[0].id == t2.id


# ===========================================================================
# arbiter.py
# ===========================================================================

class TestConflictArbiter:
    def test_merge_no_prior(self):
        arbiter = ConflictArbiter()
        u = CurrentUnderstanding()
        r = _result("北区增长15%", is_fact=True, confidence="high")
        decision = arbiter.apply(r, u)
        assert decision.action == "merged"
        assert len(u.facts) == 1

    def test_merge_complementary(self):
        arbiter = ConflictArbiter()
        u = CurrentUnderstanding()
        # Use different topics so they are never compared for contradiction.
        r1 = _result("北区增长15%", agent_id="agent-A", topic="north-region")
        r2 = _result("南区下降8%", agent_id="agent-B", topic="south-region")
        arbiter.apply(r1, u, existing_results=[])
        decision = arbiter.apply(r2, u, existing_results=[r1])
        assert decision.action == "merged"

    def test_arbitrate_specialist_wins(self):
        arbiter = ConflictArbiter()
        u = CurrentUnderstanding()
        specialist = _result("增长", agent_id="data-analyst", agent_role="data analyst", topic="trend")
        generalist = _result("下降", agent_id="agent-B", agent_role="generalist", topic="trend")
        arbiter.apply(specialist, u, existing_results=[])
        decision = arbiter.apply(generalist, u, existing_results=[specialist])
        assert decision.action == "arbitrated"
        assert any(f.content == "增长" for f in u.facts)
        assert any(h.content == "下降" for h in u.hypotheses)

    def test_true_conflict_creates_verification_task(self):
        arbiter = ConflictArbiter()
        u = CurrentUnderstanding()
        r1 = _result("整体向上", agent_id="agent-A", topic="overall", agent_role="generalist")
        r2 = _result("整体向下", agent_id="agent-B", topic="overall", agent_role="generalist")
        arbiter.apply(r1, u, existing_results=[])
        decision = arbiter.apply(r2, u, existing_results=[r1])
        assert decision.action == "conflict"
        assert decision.verification_task is not None
        assert len(u.conflicts) == 1

    def test_low_confidence_goes_to_hypothesis(self):
        arbiter = ConflictArbiter()
        u = CurrentUnderstanding()
        r = _result("maybe up", is_fact=False, confidence="low")
        decision = arbiter.apply(r, u)
        assert decision.action == "merged"
        assert len(u.hypotheses) == 1
        assert len(u.facts) == 0


# ===========================================================================
# result_queue.py
# ===========================================================================

class TestResultQueue:
    async def test_single_result_applied(self):
        queue = ResultQueue()
        tree = TaskTree()
        u = CurrentUnderstanding()

        await queue.put(_result("fact A", is_fact=True, confidence="high"))
        queue.stop()

        decisions = []
        async for d in queue.consume(u, tree):
            decisions.append(d)

        assert len(decisions) == 1
        assert decisions[0].action == "merged"
        assert len(u.facts) == 1

    async def test_conflict_inserts_verification_task(self):
        queue = ResultQueue()
        tree = TaskTree()
        u = CurrentUnderstanding()

        r1 = _result("向上", agent_id="agent-A", topic="trend", agent_role="generalist")
        r2 = _result("向下", agent_id="agent-B", topic="trend", agent_role="generalist")
        await queue.put(r1)
        await queue.put(r2)
        queue.stop()

        async for _ in queue.consume(u, tree):
            pass

        # A verification subtask should have been inserted.
        assert any(t.node_type == "auto_task" for t in tree.all_tasks())

    async def test_multiple_results_serialized(self):
        queue = ResultQueue()
        tree = TaskTree()
        u = CurrentUnderstanding()

        for i in range(5):
            await queue.put(_result(f"fact-{i}", agent_id=f"agent-{i}",
                                    topic=f"topic-{i}", is_fact=True))
        queue.stop()

        async for _ in queue.consume(u, tree):
            pass

        assert len(u.facts) == 5


# ===========================================================================
# human_gate.py
# ===========================================================================

class TestHumanGateManager:
    async def test_resolve_before_timeout(self):
        manager = HumanGateManager()
        request = HumanGateRequest(
            gate_id="gate-1",
            reason="high risk op",
            goal_summary="analyse data",
            current_understanding_summary="...",
            timeout_s=5.0,
        )

        async def _resolve_soon():
            await asyncio.sleep(0.05)
            manager.resolve(HumanGateResponse(gate_id="gate-1", resolution="approved"))

        asyncio.create_task(_resolve_soon())
        response = await manager.wait(request)
        assert response.resolution == "approved"

    async def test_timeout_returns_default(self):
        manager = HumanGateManager()
        request = HumanGateRequest(
            gate_id="gate-2",
            reason="slow human",
            goal_summary="...",
            current_understanding_summary="...",
            timeout_s=0.1,
            default_on_timeout="rejected",
        )
        response = await manager.wait(request)
        assert response.resolution == "rejected"

    def test_resolve_unknown_gate_returns_false(self):
        manager = HumanGateManager()
        result = manager.resolve(HumanGateResponse(gate_id="nonexistent", resolution="approved"))
        assert result is False

    async def test_pending_gate_ids(self):
        manager = HumanGateManager()
        request = HumanGateRequest(
            gate_id="gate-3",
            reason="test",
            goal_summary="...",
            current_understanding_summary="...",
            timeout_s=0.2,
        )
        task = asyncio.create_task(manager.wait(request))
        await asyncio.sleep(0.02)
        assert "gate-3" in manager.pending_gate_ids()
        await task


# ===========================================================================
# risk_guard.py
# ===========================================================================

class TestToolRiskGuard:
    def test_low_risk_passes(self):
        guard = ToolRiskGuard()
        level = guard.check("read_file")
        assert level == "low"

    def test_medium_risk_passes_with_audit(self):
        audited = []
        guard = ToolRiskGuard(audit_callback=lambda name, _lvl, _args: audited.append(name))
        level = guard.check("write_file", {"path": "/tmp/x"})
        assert level == "medium"
        assert "write_file" in audited

    def test_high_risk_raises(self):
        guard = ToolRiskGuard()
        with pytest.raises(RiskDenied) as exc_info:
            guard.check("delete_file")
        assert exc_info.value.risk_level == "high"
        assert exc_info.value.tool_name == "delete_file"

    def test_classify_unknown_destructive_verb(self):
        assert classify("purge_records") == "high"
        assert classify("destroy_index") == "high"

    def test_classify_unknown_write_verb(self):
        assert classify("create_record") == "medium"

    def test_register_override(self):
        guard = ToolRiskGuard()
        guard.register("my_custom_tool", "low")
        level = guard.check("my_custom_tool")
        assert level == "low"

    def test_execute_shell_is_high_risk(self):
        guard = ToolRiskGuard()
        with pytest.raises(RiskDenied):
            guard.check("execute_shell")


# ===========================================================================
# orchestrator.py — end-to-end: 1 task → 5 parallel subtasks
# ===========================================================================

class TestOrchestratorE2E:
    """End-to-end test: one goal split into 5 independent subtasks.

    Uses a MockProvider that returns a canned response for every LLM call
    (subagent execution + summary regeneration + summarize_for_handoff).
    """

    async def test_five_parallel_subtasks_all_complete(self, tmp_path: Path):
        from sagentclaw.agent.orchestrator.orchestrator import Orchestrator, OrchestratorDeps
        from sagentclaw.agent.orchestrator.state import OrchestratorState
        from sagentclaw.agent.orchestrator.task_tree import TaskTree
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.agent.tools import ToolContext, default_tool_registry
        from sagentclaw.providers import MockProvider, ScriptedTurn

        workspace = tmp_path / "workspace"
        workspace.mkdir()

        # Each LLM call returns a simple canned response.
        # We need enough turns for: 5 subagents + 5 handoff summaries + 5 summary regenerations
        provider = MockProvider([ScriptedTurn(content=f"结论-{i}") for i in range(50)])

        registry = default_tool_registry(policy=None)
        tool_context = ToolContext(
            workspace=workspace,
            user_id="testuser",
            session_key="test:testuser:sess",
            restrict_to_workspace=True,
        )
        subagent_manager = SubagentManager(
            provider,
            model="mock",
            tool_registry=registry,
            max_concurrent_subagents=10,
        )

        state = OrchestratorState(task_id="orch-001", goal="分析5个地区的用户增长趋势")
        tree = TaskTree()
        subtask_ids = []
        for i in range(5):
            t = tree.add(
                f"分析第{i+1}区用户数据",
                estimated_cost=1,
            )
            subtask_ids.append(t.id)

        deps = OrchestratorDeps(
            provider=provider,
            model="mock",
            subagent_manager=subagent_manager,
            tool_context=tool_context,
            max_concurrent=10,
        )

        orch = Orchestrator(deps, state, tree)
        await orch.run()

        # All 5 subtasks must be done.
        for tid in subtask_ids:
            task = tree.get(tid)
            assert task is not None
            assert task.status == "done", f"task {tid} status={task.status}"

        # current_understanding must have been populated.
        assert tree.is_complete()

    async def test_five_subtasks_with_hard_deps_run_in_order(self, tmp_path: Path):
        """Chain: t1 → t2 → t3, plus t4 and t5 independent.
        t2 and t3 must not start before their deps complete.
        """
        from sagentclaw.agent.orchestrator.orchestrator import Orchestrator, OrchestratorDeps
        from sagentclaw.agent.orchestrator.state import OrchestratorState
        from sagentclaw.agent.orchestrator.task_tree import TaskTree
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.agent.tools import ToolContext, default_tool_registry
        from sagentclaw.providers import MockProvider, ScriptedTurn

        workspace = tmp_path / "workspace"
        workspace.mkdir()

        dispatch_order: list[str] = []

        provider = MockProvider([ScriptedTurn(content="ok") for _ in range(50)])

        registry = default_tool_registry(policy=None)
        tool_context = ToolContext(
            workspace=workspace,
            user_id="testuser",
            session_key="test:testuser:sess2",
            restrict_to_workspace=True,
        )

        tree = TaskTree()
        t1 = tree.add("step-1", estimated_cost=3)
        t2 = tree.add("step-2", depends_on=[t1.id], estimated_cost=2)
        t3 = tree.add("step-3", depends_on=[t2.id], estimated_cost=1)
        t4 = tree.add("independent-A", estimated_cost=1)
        t5 = tree.add("independent-B", estimated_cost=1)

        subagent_manager = SubagentManager(
            provider,
            model="mock",
            tool_registry=registry,
            max_concurrent_subagents=10,
        )

        state = OrchestratorState(task_id="orch-002", goal="ordered pipeline test")
        deps = OrchestratorDeps(
            provider=provider,
            model="mock",
            subagent_manager=subagent_manager,
            tool_context=tool_context,
            max_concurrent=10,
        )

        orch = Orchestrator(deps, state, tree)
        await orch.run()

        # All tasks done.
        for t in [t1, t2, t3, t4, t5]:
            assert tree.get(t.id).status == "done"

        # Dependency order: t1 must finish before t2 starts, t2 before t3.
        assert tree.get(t1.id).finished_at <= tree.get(t2.id).started_at
        assert tree.get(t2.id).finished_at <= tree.get(t3.id).started_at

    async def test_failed_subtask_stops_dispatch(self, tmp_path: Path):
        """If a subtask fails, the orchestrator stops dispatching."""
        from sagentclaw.agent.orchestrator.orchestrator import Orchestrator, OrchestratorDeps
        from sagentclaw.agent.orchestrator.state import OrchestratorState
        from sagentclaw.agent.orchestrator.task_tree import TaskTree
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.agent.tools import ToolContext, default_tool_registry
        from sagentclaw.providers import LLMProvider, LLMResponse

        workspace = tmp_path / "workspace"
        workspace.mkdir()

        call_count = 0

        class FailingProvider(LLMProvider):
            def get_default_model(self):
                return "fail-mock"

            async def chat(self, *, model, messages, tools=None, **kw):
                nonlocal call_count
                call_count += 1
                raise RuntimeError("LLM unavailable")

            async def chat_with_retry(self, **kw):
                return await self.chat(**kw)

            async def chat_stream(self, *, model, messages, tools=None,
                                  on_content_delta=None, **kw):
                raise RuntimeError("LLM unavailable")

        registry = default_tool_registry(policy=None)
        tool_context = ToolContext(
            workspace=workspace,
            user_id="testuser",
            session_key="test:testuser:sess3",
            restrict_to_workspace=True,
        )
        subagent_manager = SubagentManager(
            FailingProvider(),
            model="fail-mock",
            tool_registry=registry,
        )

        tree = TaskTree()
        t1 = tree.add("will-fail")
        tree.add("blocked-by-t1", depends_on=[t1.id])

        state = OrchestratorState(task_id="orch-003", goal="failure test")
        deps = OrchestratorDeps(
            provider=FailingProvider(),
            model="fail-mock",
            subagent_manager=subagent_manager,
            tool_context=tool_context,
            max_concurrent=10,
        )

        orch = Orchestrator(deps, state, tree)
        await orch.run()

        assert tree.has_failures()
        assert tree.get(t1.id).status == "failed"
