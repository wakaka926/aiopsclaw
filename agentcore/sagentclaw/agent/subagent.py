"""Subagent manager.

A subagent is another :class:`AgentRunner` invocation that **inherits**
its parent's ``user_id`` + permission policy + workspace. The intent is
to let a top-level agent delegate a focused task without re-opening the
permission envelope.

Subagents run as background asyncio tasks (fire-and-forget from the
parent's perspective). The parent can observe their status via the
``my`` / ``self`` tool which reads ``SubagentManager._task_statuses``.

Concurrency is capped at ``max_concurrent_subagents`` (default 3).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from sagentclaw.agent.loop import AgentRunner, AgentRunResult, AgentRunSpec
from sagentclaw.agent.tools import ToolContext, ToolRegistry
from sagentclaw.config.schema import Settings
from sagentclaw.providers import LLMProvider


@dataclass(slots=True)
class SubagentStatus:
    """Real-time status of a running or completed subagent.

    Mirrors sagentclaw's shape so the ``my``/``self`` tool can consume it
    unchanged.
    """

    task_id: str
    label: str
    task_description: str
    started_at: float
    phase: str = "initializing"
    iteration: int = 0
    tool_events: list = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    stop_reason: str | None = None
    error: str | None = None


@dataclass
class SubagentRequest:
    """Convenience wrapper used by callers that prefer the old API."""

    system_prompt: str
    user_message: str
    max_iterations: int = 5


_DEFAULT_SYSTEM_PROMPT = (
    "You are a focused subagent. Complete the assigned task using the "
    "available tools and return a concise result."
)

_DEFAULT_MAX_CONCURRENT = 3


class SubagentManager:
    """Launch child agents that share the parent's user identity.

    The registry handed in is the same :class:`ToolRegistry` the parent
    uses, so permission filtering continues to apply — a subagent cannot
    reach tools its parent user is not allowed to use.
    """

    def __init__(
        self,
        provider: LLMProvider,
        *,
        model: str,
        tool_registry: ToolRegistry,
        settings: Settings | None = None,
        max_concurrent_subagents: int = _DEFAULT_MAX_CONCURRENT,
        event_bus: Any | None = None,
    ) -> None:
        self._runner = AgentRunner(provider)
        self._model = model
        self._tools = tool_registry
        self._settings = settings
        self.max_concurrent_subagents = max_concurrent_subagents
        self._event_bus = event_bus
        # task_id → SubagentStatus (kept until next spawn to allow inspection)
        self._task_statuses: dict[str, SubagentStatus] = {}
        self._running_tasks: dict[str, asyncio.Task[Any]] = {}
        self._task_session_keys: dict[str, str] = {}
        # Completed results for collect tool
        self._task_results: dict[str, dict[str, str]] = {}
        # Events for await_collect
        self._task_completed_events: dict[str, asyncio.Event] = {}

    # ------------------------------------------------------------------ public

    def get_running_count(self) -> int:
        """Return the number of currently running subagent tasks."""
        return sum(1 for t in self._running_tasks.values() if not t.done())

    async def spawn(
        self,
        task: str,
        *,
        label: str | None = None,
        origin_channel: str = "api",
        origin_chat_id: str = "direct",
        session_key: str | None = None,
        origin_message_id: str | None = None,
        parent_context: ToolContext | None = None,
        system_prompt: str = _DEFAULT_SYSTEM_PROMPT,
        max_iterations: int = 0,
    ) -> str:
        """Spawn a background subagent for *task*.

        Returns immediately with a status string. The subagent runs as an
        asyncio background task; its progress is visible via
        ``_task_statuses``.
        """
        task_id = uuid.uuid4().hex[:8]
        display_label = label or task[:40]

        status = SubagentStatus(
            task_id=task_id,
            label=display_label,
            task_description=task,
            started_at=time.monotonic(),
            phase="starting",
        )
        self._task_statuses[task_id] = status

        # Build a ToolContext for the child.
        if parent_context is not None:
            child_ctx = ToolContext(
                workspace=parent_context.workspace,
                user_id=parent_context.user_id,
                session_key=f"{parent_context.session_key}::sub::{task_id}",
                restrict_to_workspace=parent_context.restrict_to_workspace,
            )
        else:
            # Minimal context when called without a parent (e.g. tests).
            child_ctx = ToolContext(
                workspace=None,  # type: ignore[arg-type]
                user_id=origin_chat_id,
                session_key=f"{session_key or origin_channel + ':' + origin_chat_id}::sub::{task_id}",
                restrict_to_workspace=True,
            )

        # Publish "running" event BEFORE starting the background task,
        # so the frontend never sees a stale "completed" overwritten by "running".
        session_key_val = parent_context.session_key if parent_context is not None else (session_key or "")
        await self._publish_subagent_event_async(
            task_id, display_label, "running", task,
            session_key=session_key_val,
        )

        bg_task = asyncio.create_task(
            self._run(task_id, status, child_ctx, system_prompt, task,
                      max_iterations or (self._settings.subagent_max_iterations if self._settings else 8)),
            name=f"subagent-{task_id}",
        )
        self._running_tasks[task_id] = bg_task
        self._task_session_keys[task_id] = session_key_val
        bg_task.add_done_callback(lambda _: self._on_done(task_id))

        logger.info("[Subagent] spawned task_id={} label={!r}", task_id, display_label)

        return (
            f"Subagent spawned (task_id={task_id}, label={display_label!r}). "
            "Use `my check subagents` to monitor progress."
        )

    async def spawn_request(
        self,
        request: SubagentRequest,
        parent_context: ToolContext,
    ) -> AgentRunResult:
        """Synchronous variant — awaits the child and returns its result.

        Kept for callers that need the full :class:`AgentRunResult`
        (e.g. Dream, Heartbeat internal delegation).
        """
        task_id = uuid.uuid4().hex[:8]
        status = SubagentStatus(
            task_id=task_id,
            label=request.user_message[:40],
            task_description=request.user_message,
            started_at=time.monotonic(),
            phase="starting",
        )
        self._task_statuses[task_id] = status

        child_ctx = ToolContext(
            workspace=parent_context.workspace,
            user_id=parent_context.user_id,
            session_key=f"{parent_context.session_key}::sub::{task_id}",
            restrict_to_workspace=parent_context.restrict_to_workspace,
        )
        return await self._run(
            task_id, status, child_ctx,
            request.system_prompt, request.user_message,
            request.max_iterations or (self._settings.subagent_max_iterations if self._settings else 8),
        )

    def cancel_for_session(self, session_key: str) -> int:
        """Cancel running background subagents that belong to a parent session."""
        cancelled = 0
        for task_id, task in list(self._running_tasks.items()):
            task_session_key = self._task_session_keys.get(task_id, "")
            if task.done() or task_session_key != session_key:
                continue
            status = self._task_statuses.get(task_id)
            if status is not None:
                status.phase = "cancelled"
                status.stop_reason = "cancelled"
            task.cancel()
            cancelled += 1
        return cancelled

    async def collect_results(self, task_ids: list[str], timeout: float = 120.0) -> dict[str, dict[str, str]]:
        """Wait for specified subagents to complete and return their results.

        Blocks until all listed subagents finish or *timeout* seconds elapse.
        Returns a dict mapping task_id → {status, content, error}.
        Even if cancelled externally, partial results are returned.
        """
        # Only register a completion event for tasks that haven't finished yet.
        # If _task_results already has the result, _store_result already fired
        # (and deleted) the event — creating a new one here would never be set.
        for tid in task_ids:
            if tid not in self._task_results and tid not in self._task_completed_events:
                self._task_completed_events[tid] = asyncio.Event()

        # Wait for all to complete (or timeout)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        for tid in task_ids:
            if tid in self._task_results:
                continue  # already done, skip waiting
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            ev = self._task_completed_events.get(tid)
            if ev is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(ev.wait()), timeout=remaining)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    pass

        # Build partial results — runs even if the outer task was cancelled
        results: dict[str, dict[str, str]] = {}
        for tid in task_ids:
            results[tid] = dict(self._task_results.get(tid, {"status": "not_found"}))
        return results

    # ------------------------------------------------------------------ private

    async def _run(
        self,
        task_id: str,
        status: SubagentStatus,
        child_ctx: ToolContext,
        system_prompt: str,
        user_message: str,
        max_iterations: int,
    ) -> AgentRunResult:
        status.phase = "running"
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]

        def _on_checkpoint(payload: dict[str, Any]) -> None:
            phase = payload.get("phase", "")
            if phase == "awaiting_tools":
                status.iteration = payload.get("iteration", status.iteration)
            elif phase == "tools_completed":
                for ev in payload.get("completed_tool_results", []):
                    status.tool_events.append({"name": ev.get("name"), "status": "ok"})

        session_key = child_ctx.session_key if child_ctx else ""

        async def _checkpoint(payload: dict[str, Any]) -> None:
            _on_checkpoint(payload)

        spec = AgentRunSpec(
            initial_messages=messages,
            tools=self._tools,
            tool_context=child_ctx,
            model=self._model,
            max_iterations=max_iterations,
            checkpoint_callback=_checkpoint,
        )

        try:
            result = await self._runner.run(spec)
            status.phase = "completed"
            status.stop_reason = result.stop_reason
            logger.info(
                "[Subagent] task_id={} completed stop_reason={}",
                task_id, result.stop_reason,
            )
            self._store_result(task_id, "completed", final_content=result.final_content)
            await self._publish_subagent_event_async(task_id, status.label, "completed", session_key=session_key)
            return result
        except asyncio.CancelledError:
            status.phase = "cancelled"
            status.stop_reason = "cancelled"
            logger.info("[Subagent] task_id={} cancelled", task_id)
            self._store_result(task_id, "cancelled")
            await self._publish_subagent_event_async(task_id, status.label, "cancelled", session_key=session_key)
            raise
        except Exception as exc:
            status.phase = "error"
            status.error = f"{type(exc).__name__}: {exc}"
            logger.exception("[Subagent] task_id={} failed", task_id)
            self._store_result(task_id, "error", error=str(exc))
            await self._publish_subagent_event_async(task_id, status.label, "error", error=str(exc), session_key=session_key)
            return AgentRunResult(
                final_content=f"Subagent error: {exc}",
                messages=messages,
                stop_reason="error",
            )

    def _store_result(self, task_id: str, status: str, *, final_content: str | None = None, error: str | None = None) -> None:
        """Store subagent result and signal completion events."""
        self._task_results[task_id] = {
            "status": status,
            "content": final_content or "",
            "error": error or "",
        }
        ev = self._task_completed_events.get(task_id)
        if ev is not None:
            ev.set()
            self._task_completed_events.pop(task_id, None)

    def _on_done(self, task_id: str) -> None:
        self._running_tasks.pop(task_id, None)
        self._task_session_keys.pop(task_id, None)

    # -- event helpers -------------------------------------------------------

    @staticmethod
    def _extract_session_id(session_key: str) -> str:
        """Extract the raw session_id from a session_key like ``api:user:uuid``."""
        parts = session_key.split("::")
        raw = parts[0]
        if ":" in raw:
            return raw.rsplit(":", 1)[-1]
        return raw

    async def _publish_subagent_event_async(
        self,
        task_id: str,
        label: str,
        status: str,
        task: str | None = None,
        error: str | None = None,
        session_key: str = "",
    ) -> None:
        """Publish subagent status and task_tree_updated to EventBus (awaitable)."""
        if self._event_bus is None:
            return
        session_id = self._extract_session_id(session_key) if session_key else ""
        if not session_id:
            return
        from sagentclaw.agent.orchestrator.event_bus import OrchestratorEvent
        data: dict[str, Any] = {
            "agent_id": task_id,
            "name": label,
            "status": status,
        }
        if task:
            data["task"] = task[:200]
        if error:
            data["error"] = error

        await self._event_bus.publish(
            session_id,
            OrchestratorEvent(type="subagent_status", data=data),
        )
