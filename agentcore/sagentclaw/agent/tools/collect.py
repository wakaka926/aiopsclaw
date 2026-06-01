"""Collect tool — await spawned subagent results and return them.

Must be used **after** calling ``spawn`` one or more times.
The collect tool blocks until all specified subagents have finished,
then returns their final content.

Usage in AGENTS.md::

    1. Call spawn() for each subtask
    2. Call collect(task_ids=[...]) to await all results
    3. Synthesise the returned results into a final answer
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sagentclaw.agent.tools.base import Tool, tool_parameters
from sagentclaw.agent.tools.schema import StringSchema, tool_parameters_schema

if TYPE_CHECKING:
    from sagentclaw.agent.subagent import SubagentManager


@tool_parameters(
    tool_parameters_schema(
        task_ids=StringSchema(
            "Comma-separated list of subagent task_ids to collect, "
            "e.g. 'abc123,def456'. Get these from the spawn return value."
        ),
        required=["task_ids"],
    )
)
class CollectTool(Tool):
    """Tool to collect results from previously spawned subagents."""

    def __init__(self, manager: "SubagentManager") -> None:
        self._manager = manager

    @property
    def name(self) -> str:
        return "collect"

    @property
    def description(self) -> str:
        return (
            "Collect results from previously spawned subagents. "
            "Provide a comma-separated list of task_ids (from spawn responses). "
            "This tool blocks until all specified subagents complete, then returns "
            "their final content so you can synthesise a combined answer."
        )

    async def execute(self, task_ids: str, **kwargs: Any) -> str:
        """Wait for subagents to finish and return their results."""
        ids = [tid.strip() for tid in task_ids.split(",") if tid.strip()]
        if not ids:
            return "Error: no task_ids provided. Pass a comma-separated list."

        results = await self._manager.collect_results(ids)
        lines: list[str] = []
        for tid, result in results.items():
            status = result.get("status", "unknown")
            content = result.get("content", "")
            error = result.get("error", "")
            lines.append(f"=== subagent {tid} ({status}) ===")
            if content:
                lines.append(content[:2000])
            if error:
                lines.append(f"ERROR: {error}")
            lines.append("")

        return "\n".join(lines) if lines else "No subagent results found."
