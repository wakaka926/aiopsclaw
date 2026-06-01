"""Tool layer entry point.

Historical note: Phase 4 MVP shipped a minimal ``Tool`` class with a
``(ctx, **kwargs)`` signature. We have since ported the full sagentclaw
tool framework (``base.py`` + ``schema.py`` + ``registry.py``), which
uses a ``Tool.execute(**kwargs)`` contract and a per-turn workspace
contextvar (:mod:`sagentclaw.agent.tools.workspace_var`).

This module re-exports the ported classes and keeps the permission
gate + ``AskUserInterrupt`` + ``PermissionDenied`` + default registry
factory so callers upstream don't need to change.

Plumbing:

- Tools read the *active* workspace from the contextvar at call time.
  The runner binds it with :class:`ToolContext` before dispatching each
  tool_call batch.
- :class:`PermissionAwareRegistry` wraps the ported :class:`ToolRegistry`
  and applies :class:`PermissionPolicy` — denied tools are invisible
  to the LLM and rejected if invoked anyway.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from sagentclaw.agent.tools.ask import AskUserInterrupt
from sagentclaw.agent.tools.base import Schema, Tool, tool_parameters
from sagentclaw.agent.tools.registry import ToolRegistry as PortedToolRegistry
from sagentclaw.agent.tools.schema import (
    ArraySchema,
    BooleanSchema,
    IntegerSchema,
    StringSchema,
    tool_parameters_schema,
)
from sagentclaw.agent.tools.workspace_var import (
    bind_extra_allowed_dirs,
    bind_workspace,
    current_workspace,
    reset_extra_allowed_dirs,
    reset_workspace,
)
from sagentclaw.users.permissions import PermissionPolicy

# Holds the current ToolContext for the active tool call (set by PermissionAwareRegistry.execute)
_current_tool_context: ContextVar[ToolContext | None] = ContextVar(
    "_current_tool_context", default=None
)


def current_tool_context() -> ToolContext | None:
    """Return the ToolContext bound for the current tool call, or None."""
    return _current_tool_context.get()


class PermissionDenied(Exception):
    """Raised by the registry when a permission-gated tool is invoked
    by a user who is not allowed to use it. The runner turns this into
    a structured tool result so the LLM can explain it to the user."""

    def __init__(self, tool: str, user_id: str) -> None:
        super().__init__(f"tool {tool!r} is not permitted for user {user_id!r}")
        self.tool = tool
        self.user_id = user_id


@dataclass
class ToolContext:
    """Per-turn binding: workspace, user, session_key.

    Handed to the runner; the runner binds :mod:`workspace_var` before
    dispatching each tool batch so tools can pick up the active
    workspace from the contextvar.
    """

    workspace: Path
    user_id: str
    session_key: str
    restrict_to_workspace: bool = True
    extra_allowed_dirs: list[Path] | None = None

    @contextmanager
    def bind(self) -> Iterator["ToolContext"]:
        token_ws = bind_workspace(self.workspace)
        token_dirs = bind_extra_allowed_dirs(self.extra_allowed_dirs or [])
        try:
            yield self
        finally:
            reset_workspace(token_ws)
            reset_extra_allowed_dirs(token_dirs)


class PermissionAwareRegistry:
    """Wrapper around the ported :class:`ToolRegistry` that filters
    tools by per-user permission and enforces the filter on ``execute``.

    The runner calls :meth:`execute` inside a ``ctx.bind()`` block so
    tools see the active workspace via the workspace contextvar.
    """

    def __init__(
        self,
        inner: PortedToolRegistry | None = None,
        *,
        policy: PermissionPolicy | None = None,
    ) -> None:
        self._inner = inner or PortedToolRegistry()
        self._policy = policy

    # -- delegation --------------------------------------------------------

    def register(self, tool: Tool) -> None:
        self._inner.register(tool)

    def unregister(self, name: str) -> None:
        self._inner.unregister(name)

    def get(self, name: str) -> Tool | None:
        return self._inner.get(name)

    def names(self) -> list[str]:
        return list(self._inner.tool_names)

    # -- schema filtering --------------------------------------------------

    def schemas_all(self) -> list[dict[str, Any]]:
        return list(self._inner.get_definitions())

    def schemas_for_user(self, user_id: str) -> list[dict[str, Any]]:
        definitions = self._inner.get_definitions()
        if self._policy is None:
            return list(definitions)
        out: list[dict[str, Any]] = []
        for schema in definitions:
            name = _schema_name(schema)
            if self._policy.can_use_tool(user_id, name):
                out.append(schema)
        return out

    def copy(self) -> "PermissionAwareRegistry":
        """Return a shallow copy with an independent tool dict.

        The Tool instances themselves are shared (they are stateless), but
        register/unregister on the copy will not affect the original.
        """
        from sagentclaw.agent.tools.registry import ToolRegistry as _Inner
        inner_copy = _Inner()
        inner_copy._tools = dict(self._inner._tools)
        return PermissionAwareRegistry(inner_copy, policy=self._policy)

    # -- execution ---------------------------------------------------------

    async def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        ctx: ToolContext,
    ) -> Any:
        if self._policy is not None and not self._policy.can_use_tool(ctx.user_id, name):
            raise PermissionDenied(name, ctx.user_id)
        token_ctx = _current_tool_context.set(ctx)
        try:
            with ctx.bind():
                return await self._inner.execute(name, arguments or {})
        finally:
            _current_tool_context.reset(token_ctx)


# Backwards-compat alias.
ToolRegistry = PermissionAwareRegistry


def _schema_name(schema: dict[str, Any]) -> str:
    fn = schema.get("function")
    if isinstance(fn, dict):
        name = fn.get("name")
        if isinstance(name, str):
            return name
    name = schema.get("name")
    return name if isinstance(name, str) else ""


def default_tool_registry(policy: PermissionPolicy | None = None) -> PermissionAwareRegistry:
    """Return a registry populated with the ported default tool set.

    Tools that need runtime glue (cron service, subagent manager,
    channel bus, agent loop) are not registered here — wire them in
    the caller that has those dependencies. This factory covers the
    self-contained ones:

    * ``read_file`` / ``write_file`` / ``edit_file`` / ``list_dir``
      (ported from sagentclaw filesystem.py, with diff + hash-based
      optimistic concurrency for edits)
    * ``grep`` / ``glob`` (ported from sagentclaw search.py)
    * ``web_search`` / ``web_fetch`` (ported from sagentclaw web.py)
    * ``exec`` (ported shell, with default deny patterns + timeout)
    * ``ask_user`` (ported ask.py)
    * ``message`` (ported message.py; send_callback=None until gateway wires it)
    """
    reg = PermissionAwareRegistry(policy=policy)

    from sagentclaw.agent.tools.ask import AskUserTool
    from sagentclaw.agent.tools.aiops import PrometheusQueryTool, PrometheusRangeQueryTool
    from sagentclaw.agent.tools.filesystem import (
        EditFileTool,
        ListDirTool,
        ReadFileTool,
        WriteFileTool,
    )
    from sagentclaw.agent.tools.message import MessageTool
    from sagentclaw.agent.tools.search import GlobTool, GrepTool
    from sagentclaw.agent.tools.shell import ExecTool
    from sagentclaw.agent.tools.web import WebFetchTool, WebSearchTool

    for tool in (
        ReadFileTool(),
        WriteFileTool(),
        EditFileTool(),
        ListDirTool(),
        GrepTool(),
        GlobTool(),
        ExecTool(restrict_to_workspace=True),
        WebSearchTool(),
        WebFetchTool(),
        PrometheusQueryTool(),
        PrometheusRangeQueryTool(),
        AskUserTool(),
        MessageTool(),
    ):
        reg.register(tool)
    return reg


__all__ = [
    "ArraySchema",
    "AskUserInterrupt",
    "BooleanSchema",
    "IntegerSchema",
    "PermissionAwareRegistry",
    "PermissionDenied",
    "Schema",
    "StringSchema",
    "Tool",
    "ToolContext",
    "ToolRegistry",
    "bind_workspace",
    "current_tool_context",
    "current_workspace",
    "default_tool_registry",
    "reset_workspace",
    "tool_parameters",
    "tool_parameters_schema",
]


def __getattr__(name: str):  # pragma: no cover — tiny shim
    if name in {"ReadFileTool", "WriteFileTool", "ListDirTool", "ExecTool", "AskUserTool"}:
        from sagentclaw.agent.tools import builtin

        return getattr(builtin, name)
    raise AttributeError(name)
