"""High-level runner: envelope → loop → persist.

The worker handler for each ``bus:inbound`` envelope calls
:meth:`SessionRunner.dispatch`. Responsibilities:

- Resolve the workspace from ``(channel, user_id)``.
- Load or create the :class:`SessionRecord`.
- Build the message list via :class:`ContextBuilder` (SOUL → USER →
  MEMORY → history → current).
- Run :class:`AgentRunner` with a :class:`ToolContext` bound to the user.
- Persist the new messages onto the session record, checkpointing
  ``pending_tool_calls`` after every state transition.
- Emit one ``bus:outbound:{channel}`` envelope with the final content
  (or the ``ask_user`` question) and append the turn to memory history.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from sagentclaw.agent.audit import AuditLog
from sagentclaw.agent.autocompact import compact_session
from sagentclaw.agent.context import BuildContext, ContextBuilder
from sagentclaw.agent.loop import AgentRunner, AgentRunResult, AgentRunSpec
from sagentclaw.agent.skills import SkillsLoader, builtin_skills_dir
from sagentclaw.agent.tools import ToolContext, ToolRegistry
from sagentclaw.bus.envelope import Envelope
from sagentclaw.bus.redis_bus import RedisBus, stream_outbound
from sagentclaw.config.schema import Settings
from sagentclaw.providers import LLMProvider
from sagentclaw.session.store import SessionRecord, SessionStore
from sagentclaw.utils.trace import new_trace
from sagentclaw.workspace.resolver import WorkspaceResolver, parse_session_key


@dataclass
class RunnerDeps:
    provider: LLMProvider
    model: str
    tool_registry: ToolRegistry
    workspace_resolver: WorkspaceResolver
    session_factory: Any  # sqlalchemy sessionmaker
    settings: Settings | None = None
    bus: RedisBus | None = None
    audit: AuditLog | None = None
    skills: SkillsLoader | None = None
    restrict_to_workspace: bool = True
    autocompact_max_messages: int = 0  # 0 = disabled
    autocompact_recent_messages: int = 8
    event_bus: Any | None = None  # EventBus instance, injected by API layer
    subagent_manager: Any | None = None  # SubagentManager, injected by gateway


class SessionRunner:
    """One instance per worker process, shared across sessions."""

    def __init__(self, deps: RunnerDeps) -> None:
        self._deps = deps
        self._agent = AgentRunner(deps.provider)

    def _resolve_skills(self, workspace: Path) -> SkillsLoader | None:
        """Create a SkillsLoader scoped to the user's workspace.

        Combines workspace skills with builtin skills so both are visible.
        """
        base = self._deps.skills
        if base is None:
            return SkillsLoader(
                workspace=workspace,
                builtin_dir=builtin_skills_dir(),
            )
        return SkillsLoader(
            workspace=workspace,
            builtin_dir=base._builtin_dir or builtin_skills_dir(),
            policy=base._policy,
        )

    async def dispatch(
        self,
        envelope: Envelope,
        progress_callback: Any | None = None,
        tool_event_callback: Any | None = None,
        system_prompt: str | None = None,
        system_messages: list[dict[str, Any]] | None = None,
        request_history: list[dict[str, Any]] | None = None,
    ) -> AgentRunResult:
        """Run one inbound envelope to completion.

        The payload must contain at least ``text`` (the user message).
        Returns the :class:`AgentRunResult` so callers (tests, workers)
        can assert or forward as they see fit.
        """
        new_trace()
        channel, user_id, session_id = parse_session_key(envelope.session_key)
        text = str(envelope.payload.get("text") or "").strip()
        if not text:
            logger.warning("dropping empty envelope id={} session_key={}",
                           envelope.id, envelope.session_key)
            return AgentRunResult(
                final_content=None, messages=[], stop_reason="empty_input",
            )

        workspace = self._deps.workspace_resolver.resolve(channel, user_id)
        store = SessionStore(
            workspace,
            channel=channel,
            user_id=user_id,
            session_factory=self._deps.session_factory,
        )

        record = store.load(session_id) or SessionRecord(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
        )

        # Compact session messages before building context if over budget.
        if self._deps.autocompact_max_messages > 0:
            try:
                await compact_session(
                    record, store, self._deps.provider, self._deps.model,
                    max_messages=self._deps.autocompact_max_messages,
                    recent_messages=self._deps.autocompact_recent_messages,
                )
                # record.messages is mutated in-place by compact_session
            except Exception:
                logger.exception("autocompact failed for session {}, continuing", session_id)

        history = [
            {"role": m["role"], "content": m["content"],
             **({"tool_calls": m["tool_calls"]} if "tool_calls" in m else {}),
             **({"tool_call_id": m["tool_call_id"]} if "tool_call_id" in m else {}),
             **({"name": m["name"]} if m.get("role") == "tool" and "name" in m else {})}
            for m in record.messages
        ]

        effective_history = request_history if request_history is not None else history

        ctx_builder = ContextBuilder(
            workspace,
            skills=self._resolve_skills(workspace),
            max_recent_history=self._deps.settings.context_max_recent_history if self._deps.settings else 20,
            max_history_chars=self._deps.settings.context_max_history_chars if self._deps.settings else 16_000,
        )
        build_ctx = BuildContext(
            history=effective_history,
            user_message=text,
            user_id=user_id,
            channel=channel,
            session_id=session_id,
        )
        if system_messages is not None:
            messages = [dict(msg) for msg in system_messages if msg.get("role") == "system"]
            messages.extend(effective_history)
            messages.append({"role": "user", "content": text})
        elif system_prompt is not None:
            messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
            messages.extend(effective_history)
            messages.append({"role": "user", "content": text})
        else:
            messages = await ctx_builder.build_messages(build_ctx)

        tool_context = ToolContext(
            workspace=workspace,
            user_id=user_id,
            session_key=envelope.session_key,
            restrict_to_workspace=self._deps.restrict_to_workspace,
            extra_allowed_dirs=[builtin_skills_dir().resolve()],
        )

        record.messages.append({"role": "user", "content": text})
        store.save(record)

        streaming_assistant_index: int | None = None

        def _persisted_streaming_assistant() -> dict[str, Any] | None:
            if streaming_assistant_index is None:
                return None
            latest = store.load(session_id)
            if latest is None or streaming_assistant_index >= len(latest.messages):
                return None
            msg = latest.messages[streaming_assistant_index]
            return msg if msg.get("role") == "assistant" else None

        async def _checkpoint(payload: dict[str, Any]) -> None:
            nonlocal streaming_assistant_index
            phase = payload.get("phase")
            if phase == "assistant_delta":
                delta = payload.get("delta")
                if not isinstance(delta, str) or not delta:
                    return
                if streaming_assistant_index is None:
                    record.messages.append({"role": "assistant", "content": delta})
                    streaming_assistant_index = len(record.messages) - 1
                else:
                    current = record.messages[streaming_assistant_index]
                    current["content"] = str(current.get("content") or "") + delta
                store.save(record)
            elif phase == "awaiting_tools":
                record.metadata["pending_tool_calls"] = payload.get(
                    "pending_tool_calls", []
                )
                if streaming_assistant_index is None:
                    record.messages.append(payload["assistant_message"])
                else:
                    record.messages[streaming_assistant_index] = payload["assistant_message"]
                    streaming_assistant_index = None
                store.save(record)
            elif phase == "tools_completed":
                record.metadata.pop("pending_tool_calls", None)
                for tool_msg in payload.get("completed_tool_results", []):
                    record.messages.append(tool_msg)
                store.save(record)
            elif phase == "ask_user":
                record.metadata["awaiting_user"] = {
                    "question": payload.get("question"),
                }
                store.save(record)
            elif phase == "final_response":
                record.metadata.pop("awaiting_user", None)
                if streaming_assistant_index is None:
                    record.messages.append(payload["assistant_message"])
                else:
                    current = record.messages[streaming_assistant_index]
                    assistant_message = payload["assistant_message"]
                    persisted = _persisted_streaming_assistant()
                    final_content = str(assistant_message.get("content") or "")
                    current_content = str(current.get("content") or "")
                    is_transport_error = (
                        final_content.startswith("Error calling LLM:")
                        and "closing transport" in final_content
                    )
                    if persisted and persisted.get("stopped"):
                        current["content"] = str(persisted.get("content") or current_content)
                        current["stopped"] = True
                    elif current.get("stopped") or (is_transport_error and current_content):
                        current["stopped"] = bool(current.get("stopped"))
                    else:
                        record.messages[streaming_assistant_index] = assistant_message
                    streaming_assistant_index = None
                store.save(record)

        spec = AgentRunSpec(
            initial_messages=messages,
            tools=self._deps.tool_registry,
            tool_context=tool_context,
            model=self._deps.model,
            max_iterations=self._deps.settings.max_iterations if self._deps.settings else 0,
            max_tool_result_chars=self._deps.settings.max_tool_result_chars if self._deps.settings else 16_000,
            concurrent_tools=self._deps.settings.concurrent_tools if self._deps.settings else True,
            audit=self._deps.audit,
            checkpoint_callback=_checkpoint,
            progress_callback=progress_callback,
            tool_event_callback=tool_event_callback,
        )
        result = await self._agent.run(spec)

        # Append a history line for consolidation / dream later.
        try:
            mem = ctx_builder.memory
            preview = (result.final_content or "")[:2000]
            mem.append_history(
                f"[USER] {text}\n[ASSISTANT] {preview}",
                metadata={
                    "session_id": session_id,
                    "stop_reason": result.stop_reason,
                    "tools_used": result.tools_used,
                },
            )
        except Exception:
            logger.exception("memory history append failed for {}", envelope.session_key)

        # Fan out to the channel.
        if self._deps.bus is not None:
            reply_payload: dict[str, Any] = {
                "text": result.final_content or "",
                "stop_reason": result.stop_reason,
                "session_id": session_id,
            }
            if result.stop_reason == "ask_user":
                reply_payload["ask_user"] = True
            out_env = Envelope(
                session_key=envelope.session_key,
                channel=channel,
                user_id=user_id,
                payload=reply_payload,
            )
            await self._deps.bus.publish(stream_outbound(channel), out_env)

        return result

    async def orchestrate(
        self,
        envelope: Envelope,
        goal: str,
        subtasks: list[dict[str, Any]],
        *,
        max_concurrent: int = 10,
    ) -> "OrchestratorState":
        """Run a multi-agent orchestration session.

        *goal* is the high-level objective. *subtasks* is a list of dicts
        with keys: instruction (required), depends_on, soft_depends_on,
        node_type, priority, estimated_cost.

        The OrchestratorState is persisted in the SessionRecord metadata
        so it survives restarts. Returns the final state after all subtasks
        complete.
        """
        from sagentclaw.agent.orchestrator.orchestrator import Orchestrator, OrchestratorDeps
        from sagentclaw.agent.orchestrator.state import OrchestratorState
        from sagentclaw.agent.orchestrator.task_tree import TaskTree
        from sagentclaw.agent.subagent import SubagentManager

        channel, user_id, session_id = parse_session_key(envelope.session_key)
        workspace = self._deps.workspace_resolver.resolve(channel, user_id)
        store = SessionStore(
            workspace,
            channel=channel,
            user_id=user_id,
            session_factory=self._deps.session_factory,
        )
        record = store.load(session_id) or SessionRecord(
            session_id=session_id,
            user_id=user_id,
            channel=channel,
        )

        # Load or create orchestrator state.
        state = OrchestratorState.load_from_metadata(record.metadata)
        if state is None:
            state = OrchestratorState(
                task_id=uuid.uuid4().hex[:8],
                goal=goal,
            )

        # Load or create task tree.
        tree = TaskTree.load_from_metadata(record.metadata)
        if not tree.all_tasks():
            # Two-pass: first create all tasks to get their IDs, then wire
            # depends_on (which may be 0-based integer indices from the caller).
            created: list[Any] = []
            for t in subtasks:
                task = tree.add(
                    instruction=t["instruction"],
                    node_type=t.get("node_type", "auto_task"),
                    priority=t.get("priority", 0),
                    estimated_cost=t.get("estimated_cost", 1),
                )
                created.append(task)

            # Resolve depends_on: accept both task_id strings and int indices.
            for i, (t, task) in enumerate(zip(subtasks, created)):
                raw_deps = t.get("depends_on", [])
                raw_soft = t.get("soft_depends_on", [])

                def _resolve(deps: list) -> list[str]:
                    result = []
                    for d in deps:
                        if isinstance(d, int):
                            if 0 <= d < len(created):
                                result.append(created[d].id)
                        else:
                            result.append(str(d))
                    return result

                task.depends_on = _resolve(raw_deps)
                task.soft_depends_on = _resolve(raw_soft)

        tool_context = ToolContext(
            workspace=workspace,
            user_id=user_id,
            session_key=envelope.session_key,
            restrict_to_workspace=self._deps.restrict_to_workspace,
            extra_allowed_dirs=[builtin_skills_dir().resolve()],
        )

        # Reuse the shared SubagentManager from deps (already configured with
        # event_bus and subagent-restricted tool registry). Fall back to creating
        # a new one only when running outside the gateway (e.g. tests).
        if self._deps.subagent_manager is not None:
            subagent_manager = self._deps.subagent_manager
        else:
            subagent_manager = SubagentManager(
                self._deps.provider,
                model=self._deps.model,
                tool_registry=self._deps.tool_registry,
                settings=self._deps.settings,
                max_concurrent_subagents=max_concurrent,
                event_bus=self._deps.event_bus,
            )

        deps = OrchestratorDeps(
            provider=self._deps.provider,
            model=self._deps.model,
            subagent_manager=subagent_manager,
            tool_context=tool_context,
            max_concurrent=max_concurrent,
        )

        orch = Orchestrator(deps, state, tree,
                            event_bus=self._deps.event_bus,
                            session_id=session_id)

        def _persist() -> None:
            state.save_to_metadata(record.metadata)
            tree.save_to_metadata(record.metadata)
            store.save(record)

        try:
            final_state = await orch.run()
            _persist()
        except Exception:
            _persist()
            raise

        # Publish final summary to outbound channel.
        if self._deps.bus is not None:
            out_env = Envelope(
                session_key=envelope.session_key,
                channel=channel,
                user_id=user_id,
                payload={
                    "text": final_state.understanding.summary,
                    "stop_reason": "orchestration_complete",
                    "session_id": session_id,
                },
            )
            await self._deps.bus.publish(stream_outbound(channel), out_env)

        return final_state
