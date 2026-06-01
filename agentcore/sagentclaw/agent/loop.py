"""ReAct agent loop and runner.

The runner drives the structured tool-calling loop used by sagentclaw's
reference runtime, scoped down to Phase 4 needs:

- Tool calls come out of the provider as :class:`ToolCallRequest`
  objects (matches OpenAI / Anthropic structured-tools schema).
- Reasoning content / thinking blocks are preserved on assistant
  messages — Anthropic extended thinking needs them when the loop
  resumes.
- The runner checkpoints after every state transition (awaiting tools,
  tools completed, final response) so the worker can persist
  pending_tool_calls and recover after a crash.
- ``ask_user`` interrupts the loop: we record the question on the
  session and let the worker wait for the next inbound message.
- Permission denied → structured tool_result so the model can explain
  to the user rather than crashing the turn. Always audited.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from sagentclaw.agent.audit import AuditLog
from sagentclaw.agent.hook import AgentHook, AgentHookContext
from sagentclaw.agent.tools import (
    AskUserInterrupt,
    PermissionDenied,
    ToolContext,
    ToolRegistry,
)
from sagentclaw.providers import LLMProvider, ToolCallRequest

_MAX_TOOL_RESULT_CHARS = 16_000


@dataclass
class AgentRunSpec:
    initial_messages: list[dict[str, Any]]
    tools: ToolRegistry
    tool_context: ToolContext
    model: str
    max_iterations: int = 0  # 0 = use settings default
    max_tool_result_chars: int = _MAX_TOOL_RESULT_CHARS
    concurrent_tools: bool = True
    audit: AuditLog | None = None
    checkpoint_callback: Any | None = None  # async def(payload: dict)
    progress_callback: Any | None = None  # async def(delta: str)
    tool_event_callback: Any | None = None  # async def(event: dict)
    hook: AgentHook | None = None


@dataclass
class AgentRunResult:
    final_content: str | None
    messages: list[dict[str, Any]]
    tools_used: list[str] = field(default_factory=list)
    stop_reason: str = "completed"
    tool_events: list[dict[str, Any]] = field(default_factory=list)
    pending_tool_calls: list[dict[str, Any]] = field(default_factory=list)


def _build_assistant_message(
    content: str | None,
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    reasoning_content: str | None = None,
    thinking_blocks: list[dict] | None = None,
) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant", "content": content or ""}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    if reasoning_content:
        msg["reasoning_content"] = reasoning_content
    if thinking_blocks:
        msg["thinking_blocks"] = thinking_blocks
    return msg


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 20] + "... (truncated)"


class AgentRunner:
    """Execute one turn (possibly multi-step with tool calls) end-to-end."""

    def __init__(self, provider: LLMProvider) -> None:
        self.provider = provider

    async def run(self, spec: AgentRunSpec) -> AgentRunResult:
        messages = list(spec.initial_messages)
        tools_used: list[str] = []
        tool_events: list[dict[str, Any]] = []
        final_content: str | None = None
        stop_reason = "completed"
        pending_tool_calls: list[dict[str, Any]] = []
        hook = spec.hook

        effective_max = spec.max_iterations or 10

        tool_schemas = spec.tools.schemas_for_user(spec.tool_context.user_id)
        available_tools = [s["function"]["name"] for s in tool_schemas]
        logger.debug(
            "[AgentLoop] starting run: model={}, max_iter={}, tools={}",
            spec.model, effective_max, available_tools,
        )

        for iteration in range(effective_max):
            logger.debug("[AgentLoop] iteration {}/{}", iteration + 1, effective_max)

            hook_ctx = AgentHookContext(iteration=iteration, messages=messages)
            if hook is not None:
                await hook.before_iteration(hook_ctx)

            use_streaming = spec.progress_callback is not None or (
                hook is not None and hook.wants_streaming()
            )

            async def _on_delta(delta: str) -> None:
                if delta:
                    await self._checkpoint(spec, {
                        "phase": "assistant_delta",
                        "iteration": iteration,
                        "delta": delta,
                    })
                if spec.progress_callback is not None:
                    await spec.progress_callback(delta)
                if hook is not None and hook.wants_streaming():
                    await hook.on_stream(hook_ctx, delta)

            _t0 = time.monotonic()
            if use_streaming:
                response = await self.provider.chat_stream(
                    model=spec.model,
                    messages=messages,
                    tools=tool_schemas,
                    on_content_delta=_on_delta,
                )
            else:
                response = await self.provider.chat(
                    model=spec.model,
                    messages=messages,
                    tools=tool_schemas,
                )
            _latency = time.monotonic() - _t0

            logger.debug(
                "[AgentLoop] response: finish_reason={}, has_tool_calls={}, content_len={}",
                response.finish_reason,
                response.has_tool_calls,
                len(response.content or ""),
            )
            logger.info(
                "[AgentLoop] llm call model={} latency={:.2f}s tokens={} finish={}",
                spec.model,
                _latency,
                response.usage,
                response.finish_reason,
            )

            if response.should_execute_tools:
                tool_calls = list(response.tool_calls)
                openai_calls = [tc.to_openai_tool_call() for tc in tool_calls]
                assistant_message = _build_assistant_message(
                    response.content or "",
                    tool_calls=openai_calls,
                    reasoning_content=response.reasoning_content,
                    thinking_blocks=response.thinking_blocks,
                )
                messages.append(assistant_message)
                tools_used.extend(tc.name for tc in tool_calls)
                pending_tool_calls = openai_calls
                await self._checkpoint(spec, {
                    "phase": "awaiting_tools",
                    "iteration": iteration,
                    "assistant_message": assistant_message,
                    "pending_tool_calls": pending_tool_calls,
                })

                hook_ctx.tool_calls = openai_calls
                if hook is not None:
                    await hook.before_execute_tools(hook_ctx)

                results, events, interrupt = await self._execute_tool_calls(
                    spec, tool_calls,
                )
                tool_events.extend(events)

                completed_tool_results: list[dict[str, Any]] = []
                for call, result in zip(tool_calls, results):
                    if interrupt is not None and call.name == "ask_user":
                        continue
                    payload = self._normalize_result(
                        result, spec.max_tool_result_chars,
                    )
                    tool_message = {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": payload,
                    }
                    messages.append(tool_message)
                    completed_tool_results.append(tool_message)

                pending_tool_calls = []
                hook_ctx.tool_results = completed_tool_results
                hook_ctx.tool_events = events

                if interrupt is not None:
                    final_content = interrupt.question
                    stop_reason = "ask_user"
                    hook_ctx.stop_reason = stop_reason
                    if hook is not None:
                        await hook.after_iteration(hook_ctx)
                    await self._checkpoint(spec, {
                        "phase": "ask_user",
                        "iteration": iteration,
                        "question": interrupt.question,
                    })
                    return AgentRunResult(
                        final_content=final_content,
                        messages=messages,
                        tools_used=tools_used,
                        stop_reason=stop_reason,
                        tool_events=tool_events,
                        pending_tool_calls=[],
                    )

                await self._checkpoint(spec, {
                    "phase": "tools_completed",
                    "iteration": iteration,
                    "completed_tool_results": completed_tool_results,
                })

                hook_ctx.stop_reason = "tools_completed"
                if hook is not None:
                    await hook.after_iteration(hook_ctx)
                continue

            clean = (response.content or "").strip()

            # finish_reason=length with empty content means the model ran out of
            # tokens (e.g. reasoning/thinking consumed the budget). Retry the
            # iteration so the model can produce actual output.
            if response.finish_reason == "length" and not clean:
                logger.warning(
                    "[AgentLoop] finish_reason=length with empty content, "
                    "retrying iteration {}/{}",
                    iteration + 1, effective_max,
                )
                continue

            if use_streaming and hook is not None and hook.wants_streaming():
                await hook.on_stream_end(hook_ctx)

            final_message = _build_assistant_message(
                clean,
                reasoning_content=response.reasoning_content,
                thinking_blocks=response.thinking_blocks,
            )
            messages.append(final_message)

            stop_reason = (
                "length" if response.finish_reason == "length"
                else "error" if response.finish_reason == "error"
                else "completed"
            )
            hook_ctx.final_content = clean or None
            hook_ctx.stop_reason = stop_reason
            hook_ctx.response = response

            if hook is not None:
                clean = hook.finalize_content(hook_ctx, clean) or clean
                await hook.after_iteration(hook_ctx)

            final_content = clean or None
            await self._checkpoint(spec, {
                "phase": "final_response",
                "iteration": iteration,
                "assistant_message": final_message,
            })
            break
        else:
            stop_reason = "max_iterations"
            final_content = (
                f"(reached max_iterations={effective_max} without a final response)"
            )
            messages.append(_build_assistant_message(final_content))

        return AgentRunResult(
            final_content=final_content,
            messages=messages,
            tools_used=tools_used,
            stop_reason=stop_reason,
            tool_events=tool_events,
            pending_tool_calls=pending_tool_calls,
        )

    # ------------------------------------------------------------------ private

    @staticmethod
    def _partition_batches(
        spec: AgentRunSpec,
        tool_calls: list[ToolCallRequest],
    ) -> list[list[ToolCallRequest]]:
        """Split tool calls into serial batches; concurrent-safe tools are grouped."""
        if not spec.concurrent_tools:
            return [[tc] for tc in tool_calls]
        batches: list[list[ToolCallRequest]] = []
        current: list[ToolCallRequest] = []
        for tc in tool_calls:
            tool = spec.tools.get(tc.name)
            if tool is not None and tool.concurrency_safe:
                current.append(tc)
            else:
                if current:
                    batches.append(current)
                    current = []
                batches.append([tc])
        if current:
            batches.append(current)
        return batches

    async def _run_single_tool(
        self,
        spec: AgentRunSpec,
        call: ToolCallRequest,
    ) -> tuple[Any, dict[str, Any], AskUserInterrupt | None]:
        """Execute one tool call; return (result, event, interrupt_or_none)."""
        if spec.tool_event_callback:
            await spec.tool_event_callback({
                "phase": "calling",
                "call_id": call.id,
                "name": call.name,
                "arguments": call.arguments,
            })
        try:
            result = await spec.tools.execute(call.name, call.arguments, spec.tool_context)
            event: dict[str, Any] = {"name": call.name, "status": "ok", "call_id": call.id}
            await self._audit(spec, call.name, "allow")
            result_preview = str(result)[:200] if result else "(empty)"
            logger.debug("[AgentLoop] tool_result: {} → {}", call.name, result_preview)
            if spec.tool_event_callback:
                await spec.tool_event_callback({
                    "phase": "completed",
                    "call_id": call.id,
                    "name": call.name,
                })
            return result, event, None
        except PermissionDenied as exc:
            msg = {
                "permission_denied": True,
                "tool": exc.tool,
                "reason": (
                    f"You are not permitted to use the {exc.tool!r} tool. "
                    "Explain this to the user and suggest an alternative."
                ),
            }
            event = {
                "name": call.name,
                "status": "denied",
                "reason": str(exc),
                "call_id": call.id,
            }
            await self._audit(spec, call.name, "deny", reason=str(exc))
            if spec.tool_event_callback:
                await spec.tool_event_callback({
                    "phase": "denied",
                    "call_id": call.id,
                    "name": call.name,
                    "error": str(exc),
                })
            return json.dumps(msg, ensure_ascii=False), event, None
        except AskUserInterrupt as exc:
            event = {"name": call.name, "status": "ask_user", "call_id": call.id}
            await self._audit(spec, call.name, "allow", extra={"ask_user": True})
            return exc.question, event, exc
        except Exception as exc:  # noqa: BLE001
            logger.exception("tool {} raised", call.name)
            reason = f"{type(exc).__name__}: {exc}"
            event = {
                "name": call.name,
                "status": "error",
                "reason": reason,
                "call_id": call.id,
            }
            await self._audit(spec, call.name, "error", reason=reason)
            if spec.tool_event_callback:
                await spec.tool_event_callback({
                    "phase": "error",
                    "call_id": call.id,
                    "name": call.name,
                    "error": reason,
                })
            return f"Error: {reason}", event, None

    async def _execute_tool_calls(
        self,
        spec: AgentRunSpec,
        tool_calls: list[ToolCallRequest],
    ) -> tuple[list[Any], list[dict[str, Any]], AskUserInterrupt | None]:
        results: list[Any] = []
        events: list[dict[str, Any]] = []
        interrupt: AskUserInterrupt | None = None

        tool_names = [tc.name for tc in tool_calls]
        logger.info("[AgentLoop] executing {} tool call(s): {}", len(tool_calls), tool_names)

        batches = self._partition_batches(spec, tool_calls)
        for batch in batches:
            if len(batch) > 1:
                # 并发执行批内所有工具
                batch_results = await asyncio.gather(*(
                    self._run_single_tool(spec, tc) for tc in batch
                ))
            else:
                batch_results = [await self._run_single_tool(spec, batch[0])]

            for result, event, intr in batch_results:
                results.append(result)
                events.append(event)
                if intr is not None and interrupt is None:
                    interrupt = intr

            # 遇到 AskUserInterrupt 停止后续批次
            if interrupt is not None:
                break

        return results, events, interrupt

    @staticmethod
    def _normalize_result(result: Any, limit: int) -> Any:
        if result is None:
            return "(no output)"
        if isinstance(result, str):
            return _truncate(result, limit)
        try:
            payload = json.dumps(result, ensure_ascii=False)
        except TypeError:
            payload = str(result)
        return _truncate(payload, limit)

    async def _checkpoint(self, spec: AgentRunSpec, payload: dict[str, Any]) -> None:
        callback = spec.checkpoint_callback
        if callback is None:
            return
        try:
            await callback(payload)
        except Exception:
            logger.exception("checkpoint callback failed (phase={})", payload.get("phase"))

    async def _audit(
        self,
        spec: AgentRunSpec,
        tool: str,
        status: str,
        *,
        reason: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        if spec.audit is None:
            return
        try:
            await spec.audit.record(
                user_id=spec.tool_context.user_id,
                session_key=spec.tool_context.session_key,
                tool=tool,
                status=status,
                reason=reason,
                extra=extra,
            )
        except Exception:
            logger.exception("audit write failed for {} ({})", tool, status)
