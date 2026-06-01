"""Heartbeat service — periodic agent wake-up to check HEARTBEAT.md tasks.

Ported from sagentclaw/heartbeat/service.py with two key differences:
- Scans ALL user workspaces under workspace_root (multi-user)
- Uses sagentclaw's SessionRunner.dispatch() instead of agent.process_direct()
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Coroutine

from loguru import logger

from sagentclaw.providers import LLMProvider

_HEARTBEAT_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "heartbeat",
            "description": "Report heartbeat decision after reviewing tasks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["skip", "run"],
                        "description": "skip = nothing to do, run = has active tasks",
                    },
                    "tasks": {
                        "type": "string",
                        "description": "Natural-language summary of active tasks (required for run)",
                    },
                },
                "required": ["action"],
            },
        },
    }
]

# Workspace layout: {workspace_root}/{channel}/{user_id}/workspace/
_WORKSPACE_SUBDIR = "workspace"
_HEARTBEAT_FILENAME = "HEARTBEAT.md"


class HeartbeatService:
    """Periodic heartbeat that wakes the agent to check HEARTBEAT.md tasks.

    Two-phase execution (same as sagentclaw):
    - Phase 1 (decide): lightweight LLM tool call — skip or run?
    - Phase 2 (execute): only when run — dispatch full agent turn via on_execute

    Scans every {workspace_root}/{channel}/{user_id}/workspace/HEARTBEAT.md
    so all users are covered in a single service instance.
    """

    def __init__(
        self,
        workspace_root: Path,
        provider: LLMProvider,
        model: str,
        on_execute: Callable[[str, str, str], Coroutine[Any, Any, str | None]] | None = None,
        on_notify: Callable[[str, str, str, str], Coroutine[Any, Any, None]] | None = None,
        interval_s: int = 30 * 60,
        enabled: bool = True,
        timezone: str | None = None,
    ):
        """
        Args:
            workspace_root: root directory containing all user workspaces
            provider: LLM provider for decide/evaluate calls
            model: model name
            on_execute: async (tasks, channel, user_id) -> response_text
            on_notify: async (response, channel, user_id, session_key) -> None
            interval_s: seconds between heartbeat ticks (default 30 min)
            enabled: whether the service is active
            timezone: IANA timezone for current-time display
        """
        self._root = workspace_root
        self.provider = provider
        self.model = model
        self.on_execute = on_execute
        self.on_notify = on_notify
        self.interval_s = interval_s
        self.enabled = enabled
        self.timezone = timezone
        self._running = False
        self._task: asyncio.Task | None = None

    # -- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        if not self.enabled:
            logger.info("Heartbeat disabled")
            return
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop(), name="heartbeat")
        logger.info("Heartbeat started (every {}s)", self.interval_s)

    def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            self._task = None

    # -- main loop -----------------------------------------------------------

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(self.interval_s)
                if self._running:
                    await self._tick_all()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Heartbeat loop error")

    async def _tick_all(self) -> None:
        """Scan all user workspaces and tick each one."""
        if not self._root.exists():
            return
        for channel_dir in self._root.iterdir():
            if not channel_dir.is_dir() or channel_dir.name.startswith("_"):
                continue
            for user_dir in channel_dir.iterdir():
                if not user_dir.is_dir():
                    continue
                workspace = user_dir / _WORKSPACE_SUBDIR
                hb_file = workspace / _HEARTBEAT_FILENAME
                if not hb_file.exists():
                    continue
                try:
                    await self._tick_one(
                        workspace=workspace,
                        channel=channel_dir.name,
                        user_id=user_dir.name,
                    )
                except Exception:
                    logger.exception(
                        "Heartbeat tick failed for {}/{}", channel_dir.name, user_dir.name
                    )

    async def _tick_one(self, workspace: Path, channel: str, user_id: str) -> None:
        """Execute a single heartbeat tick for one user workspace."""
        from sagentclaw.heartbeat.evaluator import evaluate_response

        hb_file = workspace / _HEARTBEAT_FILENAME
        try:
            content = hb_file.read_text(encoding="utf-8")
        except Exception:
            return

        if not content.strip():
            return

        logger.info("Heartbeat: checking {}/{}", channel, user_id)

        action, tasks = await self._decide(content)
        if action != "run":
            logger.info("Heartbeat: {}/{} — nothing to do", channel, user_id)
            return

        logger.info("Heartbeat: {}/{} — tasks found, executing", channel, user_id)
        if not self.on_execute:
            return

        response = await self.on_execute(tasks, channel, user_id)
        if not response:
            return

        if not self._is_deliverable(response):
            logger.info("Heartbeat: suppressed non-deliverable response for {}/{}", channel, user_id)
            return

        should_notify = await evaluate_response(response, tasks, self.provider, self.model)
        if should_notify and self.on_notify:
            logger.info("Heartbeat: delivering response to {}/{}", channel, user_id)
            from sagentclaw.workspace.resolver import make_session_key
            session_key = make_session_key(channel, user_id, "heartbeat")
            await self.on_notify(response, channel, user_id, session_key)

    # -- LLM helpers ---------------------------------------------------------

    async def _decide(self, content: str) -> tuple[str, str]:
        """Phase 1: ask LLM via tool call — skip or run?"""
        from sagentclaw.utils.helpers import current_time_str

        try:
            response = await self.provider.chat_with_retry(
                messages=[
                    {
                        "role": "system",
                        "content": "You are a heartbeat agent. Call the heartbeat tool to report your decision.",
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Current Time: {current_time_str(self.timezone)}\n\n"
                            "Review the following HEARTBEAT.md and decide whether there are active tasks.\n\n"
                            f"{content}"
                        ),
                    },
                ],
                tools=_HEARTBEAT_TOOL,
                model=self.model,
            )

            if not response.should_execute_tools:
                return "skip", ""

            args = response.tool_calls[0].arguments
            return args.get("action", "skip"), args.get("tasks", "")

        except Exception:
            logger.exception("Heartbeat _decide failed")
            return "skip", ""

    @staticmethod
    def _is_deliverable(response: str) -> bool:
        text = response.lower()
        if "couldn't produce a final answer" in text:
            return False
        leaked = [
            "heartbeat.md", "judgment call:", "decision logic",
            "valid options are", "my instructions", "i am supposed to",
        ]
        return not any(p in text for p in leaked)

    async def trigger_now(self) -> None:
        """Manually trigger a full heartbeat tick across all workspaces."""
        await self._tick_all()
