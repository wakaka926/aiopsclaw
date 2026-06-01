"""Orchestrator: wires TaskTree, Scheduler, ResultQueue, and SubagentManager.

This is the top-level coordinator. It owns the dispatch loop and drives
subagents to completion while maintaining current_understanding.

Typical usage (called from SessionRunner.orchestrate)::

    orch = Orchestrator(deps, state, task_tree, tool_context)
    await orch.run()
    # state.understanding now contains the final aggregated result
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from loguru import logger

from sagentclaw.agent.orchestrator.arbiter import SubagentResult
from sagentclaw.agent.orchestrator.event_bus import EventBus, OrchestratorEvent
from sagentclaw.agent.orchestrator.human_gate import HumanGateManager, HumanGateRequest
from sagentclaw.agent.orchestrator.result_queue import ResultQueue
from sagentclaw.agent.orchestrator.state import Confidence, OrchestratorState
from sagentclaw.agent.orchestrator.task_tree import Scheduler, SubTask, TaskTree
from sagentclaw.agent.subagent import SubagentManager, SubagentRequest
from sagentclaw.agent.tools import ToolContext
from sagentclaw.providers import LLMProvider

_SUMMARY_MAX_TOKENS = 300

_SUMMARY_SYSTEM = (
    "你是一个信息提炼助手。根据用户提供的任务状态，生成一份简洁的交接摘要。"
    f"要求：最多 {_SUMMARY_MAX_TOKENS} tokens，优先保留高置信度事实，"
    "标注冲突项，列出最重要的待解问题（最多3条），不包含推理过程。"
)


@dataclass
class OrchestratorDeps:
    provider: LLMProvider
    model: str
    subagent_manager: SubagentManager
    tool_context: ToolContext
    max_concurrent: int = 10
    summary_model: str | None = None   # defaults to model if None
    human_gate_manager: HumanGateManager | None = None


class Orchestrator:
    """Drives the full orchestration loop for one task."""

    def __init__(
        self,
        deps: OrchestratorDeps,
        state: OrchestratorState,
        task_tree: TaskTree,
        event_bus: EventBus | None = None,
        session_id: str = "",
    ) -> None:
        self._deps = deps
        self._state = state
        self._tree = task_tree
        self._queue = ResultQueue()
        self._scheduler = Scheduler(task_tree, max_concurrent=deps.max_concurrent)
        self._event_bus = event_bus
        self._session_id = session_id

    # -- public --------------------------------------------------------------

    async def run(self) -> OrchestratorState:
        """Run the orchestration loop until the task tree is complete."""
        consume_task = asyncio.create_task(self._consume_loop(), name="result-consumer")

        try:
            await self._dispatch_loop()
        finally:
            self._queue.stop()
            await consume_task

        await self._regenerate_summary()

        await self._publish_event("orchestrator_completed", {
            "task_id": self._state.task_id,
            "summary": self._state.understanding.summary,
            "goal": self._state.goal,
            "node_count": len(self._tree.all_tasks()),
        })

        return self._state

    # -- dispatch loop -------------------------------------------------------

    async def _dispatch_loop(self) -> None:
        while not self._tree.is_complete():
            if self._tree.has_failures():
                logger.warning(
                    "[Orchestrator] task_id={} has failures, stopping dispatch",
                    self._state.task_id,
                )
                in_flight = list(self._scheduler._in_flight)
                for tid in in_flight:
                    self._scheduler.fail(tid, error="cancelled due to sibling failure")
                break

            batch = await self._scheduler.next_batch(timeout=5.0)
            if not batch:
                continue

            await asyncio.gather(*[self._dispatch_task(t) for t in batch])

    async def _dispatch_task(self, task: SubTask) -> None:
        logger.info(
            "[Orchestrator] dispatching task_id={} type={} instruction={!r}",
            task.id, task.node_type, task.instruction[:60],
        )

        self._publish_task_updated(task)

        if task.node_type == "human_gate":
            await self._handle_human_gate(task)
            return

        system_prompt = self._build_subagent_system_prompt(task)
        request = SubagentRequest(
            system_prompt=system_prompt,
            user_message=task.instruction,
            max_iterations=8,
        )

        try:
            result = await self._deps.subagent_manager.spawn_request(
                request, self._deps.tool_context
            )

            # SubagentManager catches exceptions internally and returns stop_reason="error".
            if result.stop_reason == "error":
                self._scheduler.fail(task.id, error=result.final_content or "subagent error")
                await self._publish_event("subagent_status", {
                    "agent_id": task.assigned_to or task.id,
                    "name": task.instruction[:40],
                    "status": "error",
                    "error": result.final_content or "subagent error",
                })
                self._publish_task_updated(task)
                return

            raw_content = result.final_content or ""
            self._scheduler.complete(task.id, result_summary=raw_content[:500])
            self._publish_task_updated(task)

            await self._publish_event("subagent_status", {
                "agent_id": task.assigned_to or task.id,
                "name": task.instruction[:40],
                "status": "completed",
            })

            if not raw_content.strip():
                logger.debug(
                    "[Orchestrator] task_id={} empty result, skipping queue",
                    task.id,
                )
                return

            # Queue raw content (truncated) — compression happens in _consume_loop after
            # ConflictArbiter has seen the original text (better conflict detection).
            await self._queue.put(SubagentResult(
                agent_id=task.assigned_to or task.id,
                task_id=task.id,
                content=raw_content[:3000],
                topic=_extract_topic(task.instruction),
                confidence=_infer_confidence(result.stop_reason),
                is_fact=(result.stop_reason == "completed"),
            ))
        except Exception as exc:
            logger.exception("[Orchestrator] task_id={} failed", task.id)
            self._scheduler.fail(task.id, error=str(exc))
            self._publish_task_updated(task)

    async def _consume_loop(self) -> None:
        async for decision in self._queue.consume(
            self._state.understanding, self._tree
        ):
            if decision.verification_task:
                self._scheduler.notify()
                await self._publish_event("conflict_detected", {
                    "decision_action": decision.action,
                    "detail": decision.detail,
                    "verification_task": decision.verification_task,
                })
            elif decision.action in ("merged", "arbitrated"):
                await self._publish_event("conflict_detected", {
                    "decision_action": decision.action,
                    "detail": decision.detail,
                })
            await self._regenerate_summary()

    # -- summary regeneration ------------------------------------------------

    async def _regenerate_summary(self) -> None:
        prompt = self._state.understanding.build_summary_prompt()
        model = self._deps.summary_model or self._deps.model
        try:
            response = await self._deps.provider.chat(
                model=model,
                messages=[
                    {"role": "system", "content": _SUMMARY_SYSTEM},
                    {"role": "user", "content": prompt},
                ],
                tools=[],
            )
            self._state.understanding.summary = (response.content or "").strip()
        except Exception:
            logger.exception("[Orchestrator] summary regeneration failed")

    # -- helpers -------------------------------------------------------------

    def _build_subagent_system_prompt(self, task: SubTask) -> str:
        summary = self._state.understanding.summary
        parts = [
            "你是一个专注的子代理，负责完成指定的子任务。",
            f"总体目标：{self._state.goal}",
        ]
        if summary:
            parts.append(f"当前已知信息摘要：\n{summary}")
        parts.append("请使用可用工具完成任务，并返回简洁的结论。")
        return "\n\n".join(parts)

    # -- human gate ----------------------------------------------------------

    async def _handle_human_gate(self, task: SubTask) -> None:
        """Block dispatch until the human gate is resolved or times out."""
        manager = self._deps.human_gate_manager
        if manager is None:
            # No manager wired — auto-approve so the tree can proceed.
            logger.warning(
                "[Orchestrator] human_gate task_id={} has no HumanGateManager, auto-approving",
                task.id,
            )
            self._scheduler.complete(task.id)
            return

        await self._publish_event("human_gate", {
            "gate_id": task.id,
            "reason": task.instruction,
            "goal": self._state.goal,
            "summary": self._state.understanding.summary,
        })

        request = HumanGateRequest(
            gate_id=task.id,
            reason=task.instruction,
            goal_summary=self._state.goal,
            current_understanding_summary=self._state.understanding.summary,
        )
        response = await manager.wait(request)

        await self._publish_event("human_gate_resolved", {
            "gate_id": task.id,
            "resolution": response.resolution,
            "message": response.message,
        })

        if response.resolution in ("approved", "info_provided"):
            self._scheduler.complete(task.id)
        else:
            # rejected / modified / timeout-default → fail the gate so
            # hard-dependent tasks are blocked and has_failures() stops dispatch.
            self._scheduler.fail(task.id, error=f"human_gate {response.resolution}")

    # -- event helpers -------------------------------------------------------

    async def _publish_event(self, event_type: str, data: dict[str, Any]) -> None:
        if self._event_bus is not None and self._session_id:
            from sagentclaw.agent.orchestrator.event_bus import OrchestratorEvent
            await self._event_bus.publish(
                self._session_id,
                OrchestratorEvent(type=event_type, data=data),
            )

    def _publish_task_updated(self, task: SubTask) -> None:
        """Publish task_tree_updated with current snapshot of all nodes."""
        if self._event_bus is None or not self._session_id:
            return
        nodes = []
        for t in self._tree.all_tasks():
            nodes.append({
                "id": t.id,
                "instruction": t.instruction,
                "node_type": t.node_type,
                "status": t.status,
                "depends_on": list(t.depends_on),
                "soft_depends_on": list(t.soft_depends_on),
                "assigned_to": t.assigned_to,
                "result_summary": t.result_summary,
                "error": t.error,
                "priority": t.priority,
                "estimated_cost": t.estimated_cost,
            })
        # Fire-and-forget: don't block dispatch on event publishing.
        asyncio.ensure_future(
            self._event_bus.publish(
                self._session_id,
                OrchestratorEvent(type="task_tree_updated", data={
                    "nodes": nodes,
                    "updated_node_id": task.id,
                }),
            )
        )


def _extract_topic(instruction: str) -> str | None:
    """Best-effort topic extraction from instruction text."""
    if len(instruction) <= 60:
        return instruction
    return instruction[:60]


def _infer_confidence(stop_reason: str | None) -> Confidence:
    if stop_reason == "completed":
        return "high"
    if stop_reason in ("max_iterations", "ask_user"):
        return "medium"
    return "low"
