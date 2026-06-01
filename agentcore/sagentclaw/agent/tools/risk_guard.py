"""Tool risk guard — L3 risk classification and enforcement.

Inserted before ToolRegistry.execute() to intercept high-risk tool calls
and route them through the Orchestrator's human_gate mechanism.

Risk levels:
  low    — read-only, safe, auto-execute
  medium — write/notify, auto-execute + audit log
  high   — destructive/irreversible, block and raise RiskDenied

Callers catch RiskDenied and insert a human_gate into the task tree.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

RiskLevel = Literal["low", "medium", "high"]


# Tool name → risk level. Unlisted tools default to "medium".
_TOOL_RISK_MAP: dict[str, RiskLevel] = {
    # low risk — read only
    "read_file": "low",
    "list_files": "low",
    "search_files": "low",
    "query_database_readonly": "low",
    "web_search": "low",
    "web_fetch": "low",
    # medium risk — write / external calls
    "write_file": "medium",
    "append_file": "medium",
    "call_api": "medium",
    "send_message": "medium",
    "create_file": "medium",
    # high risk — destructive / irreversible
    "delete_file": "high",
    "delete_directory": "high",
    "execute_shell": "high",
    "run_code": "high",
    "write_database": "high",
    "drop_table": "high",
    "deploy": "high",
    "send_email": "high",
}


@dataclass
class RiskDenied(Exception):
    """Raised when a high-risk tool call is blocked pending human approval."""

    tool_name: str
    risk_level: RiskLevel
    reason: str

    def __str__(self) -> str:
        return (
            f"Tool '{self.tool_name}' blocked (risk={self.risk_level}): {self.reason}"
        )


def classify(tool_name: str, arguments: dict[str, Any] | None = None) -> RiskLevel:
    """Return the risk level for a tool call.

    Falls back to argument-based heuristics when the tool is not in the
    static map (e.g. dynamically registered MCP tools).
    """
    if tool_name in _TOOL_RISK_MAP:
        return _TOOL_RISK_MAP[tool_name]

    # Heuristic: tool names containing destructive verbs → high
    name_lower = tool_name.lower()
    if any(kw in name_lower for kw in ("delete", "drop", "destroy", "purge", "wipe")):
        return "high"
    if any(kw in name_lower for kw in ("write", "create", "update", "send", "post", "exec")):
        return "medium"
    return "medium"


class ToolRiskGuard:
    """Wraps tool execution with risk classification and enforcement.

    Usage::

        guard = ToolRiskGuard()
        try:
            guard.check(tool_name, arguments)
        except RiskDenied as e:
            # insert human_gate, do not execute
            raise
        # safe to execute
    """

    def __init__(self, audit_callback: "((str, RiskLevel, dict) -> None) | None" = None) -> None:
        self._audit = audit_callback

    def check(self, tool_name: str, arguments: dict[str, Any] | None = None) -> RiskLevel:
        """Check risk level. Raises RiskDenied for high-risk tools.

        Returns the risk level for low/medium tools so callers can decide
        whether to write an audit log entry.
        """
        level = classify(tool_name, arguments)

        if self._audit and level in ("medium", "high"):
            self._audit(tool_name, level, arguments or {})

        if level == "high":
            raise RiskDenied(
                tool_name=tool_name,
                risk_level=level,
                reason=(
                    "This operation is irreversible or has broad impact. "
                    "Human approval is required before execution."
                ),
            )

        return level

    def register(self, tool_name: str, level: RiskLevel) -> None:
        """Override or add a risk classification at runtime."""
        _TOOL_RISK_MAP[tool_name] = level
