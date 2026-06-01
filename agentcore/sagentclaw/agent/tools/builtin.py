"""Built-in tools rewritten on top of the ported ``Tool`` / ``Schema`` base.

These stand in until the full sagentclaw tool catalog is ported; they
provide enough surface area for the runner, audit, and permission
plumbing to stay functional.

Each tool reads the active workspace from the
:mod:`sagentclaw.agent.tools.workspace_var` contextvar, which the
session runner binds per turn.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

# Direct imports avoid the circular route through ``sagentclaw.agent.tools``
# (this module is imported *by* that package's __init__).
from sagentclaw.agent.tools.ask import AskUserInterrupt
from sagentclaw.agent.tools.base import Tool, tool_parameters
from sagentclaw.agent.tools.schema import (
    IntegerSchema,
    StringSchema,
    tool_parameters_schema,
)
from sagentclaw.agent.tools.workspace_var import current_workspace


def _require_workspace() -> Path:
    ws = current_workspace(Path("/tmp/sagentclaw-unbound"))
    return ws


def _ensure_inside_workspace(path: str | Path) -> Path:
    workspace = _require_workspace().resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = workspace / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(workspace)
    except ValueError as exc:
        raise ValueError(f"path {str(resolved)!r} is outside workspace") from exc
    return resolved


@tool_parameters(
    tool_parameters_schema(
        path=StringSchema("Path relative to the workspace root."),
        max_bytes=IntegerSchema(
            64_000,
            description="Optional read limit in bytes (default 64000).",
            minimum=1,
        ),
        required=["path"],
    )
)
class ReadFileTool(Tool):
    concurrency_safe = True

    @property
    def name(self) -> str:
        return "read_file"

    @property
    def description(self) -> str:
        return "Read a text file from the workspace. Returns the file contents."

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, *, path: str, max_bytes: int = 64_000, **_kw: Any) -> Any:
        try:
            resolved = _ensure_inside_workspace(path)
        except ValueError as exc:
            return f"Error: {exc}"
        if not resolved.exists():
            return f"Error: file not found: {path}"
        if not resolved.is_file():
            return f"Error: not a file: {path}"
        data = resolved.read_bytes()[:max_bytes]
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return f"Error: file is not UTF-8: {path}"


@tool_parameters(
    tool_parameters_schema(
        path=StringSchema("Path relative to the workspace root."),
        content=StringSchema("File contents (UTF-8)."),
        required=["path", "content"],
    )
)
class WriteFileTool(Tool):
    @property
    def name(self) -> str:
        return "write_file"

    @property
    def description(self) -> str:
        return "Write a text file under the workspace. Overwrites if it exists."

    async def execute(self, *, path: str, content: str, **_kw: Any) -> Any:
        try:
            resolved = _ensure_inside_workspace(path)
        except ValueError as exc:
            return f"Error: {exc}"
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(content, encoding="utf-8")
        workspace = _require_workspace().resolve()
        return f"wrote {len(content)} chars to {resolved.relative_to(workspace)}"


@tool_parameters(
    tool_parameters_schema(
        path=StringSchema("Directory relative to workspace root."),
    )
)
class ListDirTool(Tool):
    concurrency_safe = True

    @property
    def name(self) -> str:
        return "list_dir"

    @property
    def description(self) -> str:
        return "List entries under a workspace directory."

    @property
    def read_only(self) -> bool:
        return True

    async def execute(self, *, path: str = ".", **_kw: Any) -> Any:
        try:
            resolved = _ensure_inside_workspace(path)
        except ValueError as exc:
            return f"Error: {exc}"
        if not resolved.exists():
            return f"Error: not found: {path}"
        if not resolved.is_dir():
            return f"Error: not a directory: {path}"
        entries = sorted(
            ("dir" if p.is_dir() else "file", p.name) for p in resolved.iterdir()
        )
        return "\n".join(f"{kind}\t{name}" for kind, name in entries)


@tool_parameters(
    tool_parameters_schema(
        command=StringSchema("Shell command to run."),
        timeout=IntegerSchema(
            30,
            description="Kill the command after this many seconds (default 30).",
            minimum=1,
        ),
        required=["command"],
    )
)
class ExecTool(Tool):
    @property
    def name(self) -> str:
        return "exec"

    @property
    def description(self) -> str:
        return "Run a shell command from the workspace root. Returns stdout + stderr."

    async def execute(self, *, command: str, timeout: int = 30, **_kw: Any) -> Any:
        workspace = _require_workspace()
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(workspace),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "PWD": str(workspace)},
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            return f"Error: command timed out after {timeout}s"
        return json.dumps({
            "exit_code": proc.returncode,
            "stdout": stdout.decode("utf-8", errors="replace")[:16_000],
            "stderr": stderr.decode("utf-8", errors="replace")[:16_000],
        }, ensure_ascii=False)


@tool_parameters(
    tool_parameters_schema(
        question=StringSchema("What to ask the user."),
        required=["question"],
    )
)
class AskUserTool(Tool):
    @property
    def name(self) -> str:
        return "ask_user"

    @property
    def description(self) -> str:
        return (
            "Ask the user a clarifying question. The agent will pause until the "
            "user replies; the reply becomes the next user message."
        )

    async def execute(self, *, question: str, **_kw: Any) -> Any:
        raise AskUserInterrupt(question)
