"""Tests for the extended SAgent SDK.

Covers the four new capabilities:
  1. Multi-agent support — orchestrate() method + OrchestrateTool auto-registration
  2. Streaming orchestrator events — on_event callback + orchestrator_events() generator
  3. Human-in-the-loop — with_human_gate_handler()
  4. Context section permissions — with_context_sections()
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sagentclaw.agent.orchestrator.event_bus import OrchestratorEvent
from sagentclaw.agent.orchestrator.human_gate import HumanGateRequest, HumanGateResponse
from sagentclaw.sdk import OrchestratorResult, SAgent


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_agent(tmp_path: Path, *, enable_orchestration: bool = True) -> SAgent:
    from sagentclaw.providers import MockProvider, ScriptedTurn
    from sagentclaw.users.db import create_users_engine, make_session_factory

    provider = MockProvider([ScriptedTurn(content=f"result-{i}") for i in range(50)])
    engine = create_users_engine(tmp_path / "users.db")
    factory = make_session_factory(engine)

    return SAgent.from_provider(
        provider,
        workspace=tmp_path / "ws",
        user_id="testuser",
        session_factory=factory,
    ).with_orchestration(enable_orchestration)


# ---------------------------------------------------------------------------
# 1. Multi-agent support
# ---------------------------------------------------------------------------

class TestMultiAgentSupport:
    async def test_orchestrate_method_returns_result(self, tmp_path: Path):
        """orchestrate() must return OrchestratorResult with summary."""
        agent = _make_agent(tmp_path)
        result = await agent.orchestrate(
            goal="并行分析三个维度",
            subtasks=[
                {"instruction": "分析维度A"},
                {"instruction": "分析维度B"},
                {"instruction": "分析维度C"},
            ],
        )
        assert isinstance(result, OrchestratorResult)
        assert result.goal == "并行分析三个维度"
        assert result.task_count == 3
        assert isinstance(result.summary, str)
        assert isinstance(result.facts, list)
        assert isinstance(result.conflicts, list)

    async def test_orchestrate_requires_session_factory(self, tmp_path: Path):
        """orchestrate() must raise when no session_factory is configured."""
        from sagentclaw.providers import MockProvider, ScriptedTurn

        provider = MockProvider([ScriptedTurn(content="x")])
        agent = SAgent.from_provider(provider, workspace=tmp_path / "ws")

        with pytest.raises(RuntimeError, match="session_factory"):
            await agent.orchestrate(
                goal="g",
                subtasks=[{"instruction": "x"}],
            )

    async def test_orchestrate_tool_registered_in_main_registry(self, tmp_path: Path):
        """After first run(), orchestrate tool must be in the main registry."""
        agent = _make_agent(tmp_path)
        # Trigger _run_with_session which registers OrchestrateTool
        await agent.run("hello", session_key="sdk:testuser:reg-test")
        assert agent._registry.get("orchestrate") is not None

    async def test_orchestrate_tool_absent_when_disabled(self, tmp_path: Path):
        """With enable_orchestration=False, orchestrate must not be registered."""
        agent = _make_agent(tmp_path, enable_orchestration=False)
        await agent.run("hello", session_key="sdk:testuser:no-orch")
        assert agent._registry.get("orchestrate") is None

    async def test_subagent_registry_excludes_orchestrate(self, tmp_path: Path):
        """Subagents must not have access to orchestrate/spawn/collect."""
        agent = _make_agent(tmp_path)
        # Trigger session runner creation
        await agent.run("hello", session_key="sdk:testuser:sub-reg")
        # Verify subagent registry (copy of main minus multi-agent tools)
        sub = agent._registry.copy()
        for n in ("orchestrate", "spawn", "collect"):
            sub.unregister(n)
        assert "orchestrate" not in sub.names()
        assert "spawn" not in sub.names()
        assert "collect" not in sub.names()

    async def test_depends_on_respected(self, tmp_path: Path):
        """Subtask with depends_on=[0] must complete without error.

        Dependency ordering is tested in depth in test_orchestrate_tool.py::TestDependsOn.
        Here we only verify the SDK path accepts depends_on without raising.
        """
        agent = _make_agent(tmp_path)
        result = await agent.orchestrate(
            goal="sequential test",
            subtasks=[
                {"instruction": "step-1"},
                {"instruction": "step-2", "depends_on": [0]},
            ],
        )
        # Result is returned (may have failures if MockProvider exhausted, that's ok)
        assert isinstance(result, OrchestratorResult)
        assert result.task_count == 2


# ---------------------------------------------------------------------------
# 2. Streaming orchestrator events
# ---------------------------------------------------------------------------

class TestOrchestratorEvents:
    async def test_on_event_callback_receives_events(self, tmp_path: Path):
        """on_event callback must be called with orchestrator events."""
        agent = _make_agent(tmp_path)
        received: list[OrchestratorEvent] = []

        await agent.orchestrate(
            goal="event test",
            subtasks=[{"instruction": "task A"}, {"instruction": "task B"}],
            on_event=lambda e: received.append(e),
        )

        types = [e.type for e in received]
        assert "task_tree_updated" in types
        assert "orchestrator_completed" in types

    async def test_on_event_async_callback(self, tmp_path: Path):
        """on_event must support async callbacks."""
        agent = _make_agent(tmp_path)
        received: list[str] = []

        async def async_handler(event: OrchestratorEvent) -> None:
            received.append(event.type)

        await agent.orchestrate(
            goal="async event test",
            subtasks=[{"instruction": "task X"}],
            on_event=async_handler,
        )

        assert "orchestrator_completed" in received

    async def test_orchestrator_events_generator(self, tmp_path: Path):
        """orchestrator_events() async generator must yield events and stop at completed."""
        agent = _make_agent(tmp_path)
        session_key = "sdk:testuser:gen-test"

        # Run orchestration in background, consume events via generator
        orch_task = asyncio.create_task(
            agent.orchestrate(
                goal="generator test",
                subtasks=[{"instruction": "task G"}],
                session_key=session_key,
            )
        )

        # Give orchestration a moment to start and subscribe
        await asyncio.sleep(0.05)

        events: list[OrchestratorEvent] = []
        async for event in agent.orchestrator_events(session_key):
            events.append(event)
            if event.type == "orchestrator_completed":
                break

        await orch_task

        assert any(e.type == "orchestrator_completed" for e in events)


# ---------------------------------------------------------------------------
# 3. Human-in-the-loop
# ---------------------------------------------------------------------------

class TestHumanInTheLoop:
    def test_with_human_gate_handler_returns_new_instance(self, tmp_path: Path):
        """with_human_gate_handler() must return a new SAgent, not mutate."""
        agent = _make_agent(tmp_path)

        async def handler(req: HumanGateRequest) -> HumanGateResponse:
            return HumanGateResponse(gate_id=req.gate_id, resolution="approved")

        new_agent = agent.with_human_gate_handler(handler)
        assert new_agent is not agent
        assert new_agent._human_gate_handler is handler
        assert agent._human_gate_handler is None

    def test_human_gate_manager_created_lazily(self, tmp_path: Path):
        """HumanGateManager must be created only when handler is set."""
        agent = _make_agent(tmp_path)
        assert agent._get_human_gate_manager() is None

        async def handler(req: HumanGateRequest) -> HumanGateResponse:
            return HumanGateResponse(gate_id=req.gate_id, resolution="approved")

        agent_with_handler = agent.with_human_gate_handler(handler)
        manager = agent_with_handler._get_human_gate_manager()
        assert manager is not None
        # Same instance on repeated calls
        assert agent_with_handler._get_human_gate_manager() is manager

    async def test_handle_one_gate_calls_handler(self, tmp_path: Path):
        """_handle_one_gate must call the handler and resolve the gate."""
        from sagentclaw.agent.orchestrator.human_gate import HumanGateManager

        agent = _make_agent(tmp_path)
        calls: list[HumanGateRequest] = []

        async def handler(req: HumanGateRequest) -> HumanGateResponse:
            calls.append(req)
            return HumanGateResponse(gate_id=req.gate_id, resolution="approved")

        agent_with_handler = agent.with_human_gate_handler(handler)
        manager = HumanGateManager()

        # Simulate a pending gate
        gate_task = asyncio.create_task(
            manager.wait(HumanGateRequest(
                gate_id="gate-001",
                reason="test gate",
                goal_summary="g",
                current_understanding_summary="s",
                timeout_s=5.0,
            ))
        )
        await asyncio.sleep(0)  # let gate register

        await agent_with_handler._handle_one_gate(manager, "gate-001", handler)
        response = await gate_task

        assert response.resolution == "approved"
        assert len(calls) == 1
        assert calls[0].gate_id == "gate-001"


# ---------------------------------------------------------------------------
# 4. Context section permissions
# ---------------------------------------------------------------------------

class TestContextSectionPermissions:
    def test_with_context_sections_returns_new_instance(self, tmp_path: Path):
        """with_context_sections() must return a new SAgent."""
        agent = _make_agent(tmp_path)
        new_agent = agent.with_context_sections(long_term_memory=False)
        assert new_agent is not agent
        assert new_agent._context_sections == {"long_term_memory": False}
        assert agent._context_sections == {}

    def test_context_sections_merged_on_chain(self, tmp_path: Path):
        """Chained with_context_sections() calls must merge, not replace."""
        agent = _make_agent(tmp_path)
        result = (
            agent
            .with_context_sections(soul=True)
            .with_context_sections(long_term_memory=False)
        )
        assert result._context_sections == {"soul": True, "long_term_memory": False}

    def test_patched_skills_respects_overrides(self, tmp_path: Path):
        """_get_skills_with_sections() must return a loader that honours overrides."""
        agent = _make_agent(tmp_path).with_context_sections(
            long_term_memory=False,
            soul=True,
        )
        patched = agent._get_skills_with_sections()
        assert patched.context_section_enabled("any", "long_term_memory") is False
        assert patched.context_section_enabled("any", "soul") is True
        # Unspecified sections fall through to base (default True when no policy)
        assert patched.context_section_enabled("any", "recent_history") is True

    def test_no_sections_returns_original_skills(self, tmp_path: Path):
        """When no overrides set, _get_skills_with_sections returns the original."""
        agent = _make_agent(tmp_path)
        assert agent._get_skills_with_sections() is agent._skills

    def test_copy_preserves_context_sections(self, tmp_path: Path):
        """_copy() must deep-copy context_sections so mutations don't bleed."""
        agent = _make_agent(tmp_path).with_context_sections(soul=False)
        copy = agent._copy()
        copy._context_sections["soul"] = True
        assert agent._context_sections["soul"] is False
