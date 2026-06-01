"""OrchestrateTool — the single entry point for multi-agent execution.

The main agent (LLM) calls this tool when a task requires parallel
sub-tasks. The Orchestrator takes full ownership of scheduling,
dispatching subagents, and aggregating results. The main agent never
calls spawn/collect directly.

Usage by LLM::

    orchestrate(
        goal="从技术、成本、时间三个维度分析XX方案",
        subtasks='[
            {"instruction": "分析技术可行性"},
            {"instruction": "评估成本"},
            {"instruction": "评估时间周期"}
        ]'
    )
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from sagentclaw.agent.tools.base import Tool, tool_parameters
from sagentclaw.agent.tools.schema import StringSchema, tool_parameters_schema

if TYPE_CHECKING:
    from sagentclaw.agent.runner import SessionRunner


@tool_parameters(
    tool_parameters_schema(
        goal=StringSchema("The high-level objective for the multi-agent task"),
        subtasks=StringSchema(
            "JSON array of subtask objects. Each object must have an 'instruction' field (string). "
            "Optional fields: 'depends_on' (list of instruction indices that must complete first, 0-based), "
            "'priority' (int, higher = dispatched first), 'estimated_cost' (int). "
            "Example: [{\"instruction\": \"分析技术可行性\"}, {\"instruction\": \"评估成本\"}]"
        ),
        required=["goal", "subtasks"],
    )
)
class OrchestrateTool(Tool):
    """Decompose a complex task into parallel subtasks managed by the Orchestrator."""

    def __init__(self, runner: "SessionRunner") -> None:
        self._runner = runner

    @property
    def name(self) -> str:
        return "orchestrate"

    @property
    def description(self) -> str:
        return (
            "Decompose a complex task into parallel subtasks and let the Orchestrator "
            "manage scheduling, execution, and result aggregation. Use this when the "
            "task has multiple independent dimensions (e.g. analyse from 3 angles, "
            "compare N options, research M topics in parallel). "
            "The Orchestrator runs all subtasks concurrently and returns a synthesised summary."
        )

    async def execute(self, goal: str, subtasks: str, **kwargs: Any) -> str:
        from sagentclaw.agent.tools import current_tool_context
        from sagentclaw.bus.envelope import Envelope

        ctx = current_tool_context()
        if ctx is None:
            return "Error: orchestrate tool has no tool context — cannot start Orchestrator."

        try:
            parsed: list[dict[str, Any]] = json.loads(subtasks)
        except (json.JSONDecodeError, ValueError) as exc:
            return f"Error: subtasks must be a valid JSON array. Parse error: {exc}"

        if not isinstance(parsed, list) or not parsed:
            return "Error: subtasks must be a non-empty JSON array."

        for i, t in enumerate(parsed):
            if not isinstance(t, dict) or not t.get("instruction"):
                return f"Error: subtask[{i}] must be an object with an 'instruction' field."

        # Reconstruct a minimal envelope from the current tool context.
        envelope = Envelope(
            session_key=ctx.session_key,
            channel="api",
            user_id=ctx.user_id,
            payload={"text": goal},
        )

        try:
            final_state = await self._runner.orchestrate(
                envelope,
                goal=goal,
                subtasks=parsed,
            )
        except Exception as exc:
            return f"Orchestration failed: {type(exc).__name__}: {exc}"

        summary = final_state.understanding.summary or "(no summary generated)"
        facts_count = len(final_state.understanding.facts)
        conflicts_count = len(final_state.understanding.conflicts)

        lines = [
            f"Orchestration complete. Goal: {goal}",
            f"Subtasks: {len(parsed)} | Facts gathered: {facts_count} | Conflicts: {conflicts_count}",
            "",
            "Summary:",
            summary,
        ]
        if final_state.understanding.conflicts:
            lines.append("")
            lines.append("Unresolved conflicts:")
            for c in final_state.understanding.conflicts:
                lines.append(f"  - {c.topic}")

        return "\n".join(lines)
