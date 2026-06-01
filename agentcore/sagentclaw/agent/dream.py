"""Dream consolidator: distill ``history.jsonl`` into ``MEMORY.md``.

The runner appends one short summary per turn to ``history.jsonl``.
Left alone the file grows forever and the system prompt only ever sees
its tail (``ContextBuilder`` injects up to ~20 lines as
"Recent History"). Long-term knowledge — user preferences, recurring
topics, project state — never escapes into ``MEMORY.md``.

This module closes that loop:

- :class:`DreamConsolidator` reads entries with ``cursor > .dream_cursor``,
  asks the LLM to merge them into the existing ``MEMORY.md``, writes
  the result back, and advances the cursor.
- :class:`DreamScheduler` runs the consolidator periodically across
  every workspace under the configured root.

Both are intentionally cheap to instantiate so they can be wired into
the worker lifecycle without a service registry.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from sagentclaw.agent.memory import MemoryStore
from sagentclaw.providers import LLMProvider

_MEMORY_BLOCK_RE = re.compile(
    r"<memory>\s*(.*?)\s*</memory>", re.DOTALL | re.IGNORECASE
)

_DEFAULT_INITIAL_MEMORY = (
    "# 长期记忆\n"
    "此文件存储了应在不同会话之间保持的重要信息。\n\n"
    "## 用户信息\n（关于用户的重要信息）\n\n"
    "## 首选项\n（随时间学习到的用户偏好）\n\n"
    "## 项目背景\n（关于正在进行的项目信息）\n\n"
    "## 重要提示\n（需牢记的事项）\n\n"
    "---\n*当需要记住重要信息时，此文件将由sagentclaw自动更新。*\n"
)

_DREAM_PROMPT = """\
你是 sagentclaw 的"梦境整合器"，负责把最近的对话蒸馏成长期记忆。

【当前 MEMORY.md】
{current_memory}

【新增的对话事件（按时间顺序）】
{events}

请基于上述材料更新 MEMORY.md：
- 保留对未来对话有用的信息：用户身份/偏好、长期项目背景、稳定的事实和约定。
- 合并重复信息，删除明显过时或自相矛盾的条目。
- 不要把一次性的闲聊、调试日志、临时任务写进来。
- 输出整篇新的 MEMORY.md，使用与原文件相同的中文标题结构（## 用户信息 / ## 首选项 / ## 项目背景 / ## 重要提示）。
- 如果某一节没有可写内容，保留小节标题并写一行简短占位（例如"（暂无）"）。

只输出 MEMORY.md 的新版本，包裹在 <memory>...</memory> 标签之间，不要任何其他解释。
"""


@dataclass
class DreamResult:
    workspace: Path
    consumed: int  # number of history entries consolidated
    advanced_to: int  # new dream_cursor value
    skipped_reason: str | None = None  # set when the run was a no-op


class DreamConsolidator:
    """Per-workspace consolidator. Cheap to instantiate; one per call is fine."""

    def __init__(
        self,
        provider: LLMProvider,
        model: str,
        *,
        min_unprocessed: int = 5,
        max_events_per_run: int = 200,
        max_event_chars: int = 1200,
    ) -> None:
        self._provider = provider
        self._model = model
        self._min_unprocessed = max(1, min_unprocessed)
        self._max_events = max(1, max_events_per_run)
        self._max_event_chars = max(200, max_event_chars)

    async def consolidate(self, workspace: Path) -> DreamResult:
        store = MemoryStore(workspace)
        cursor = store.get_last_dream_cursor()
        pending = store.read_unprocessed_history(cursor)

        if len(pending) < self._min_unprocessed:
            return DreamResult(
                workspace=workspace,
                consumed=0,
                advanced_to=cursor,
                skipped_reason=f"not enough new history ({len(pending)}<{self._min_unprocessed})",
            )

        # Cap work per run so a single dream call never blows the context.
        batch = pending[: self._max_events]
        current_memory = store.read_memory().strip() or _DEFAULT_INITIAL_MEMORY
        events_text = self._format_events(batch)

        prompt = _DREAM_PROMPT.format(
            current_memory=current_memory,
            events=events_text,
        )

        try:
            response = await self._provider.chat_with_retry(
                messages=[{"role": "user", "content": prompt}],
                model=self._model,
            )
        except Exception:
            logger.exception("dream LLM call failed for {}", workspace)
            return DreamResult(
                workspace=workspace,
                consumed=0,
                advanced_to=cursor,
                skipped_reason="llm_error",
            )

        if response.finish_reason == "error" or not response.content:
            logger.warning(
                "dream LLM returned error for {}: {}",
                workspace,
                (response.content or "")[:120],
            )
            return DreamResult(
                workspace=workspace,
                consumed=0,
                advanced_to=cursor,
                skipped_reason="llm_error",
            )

        new_memory = self._extract_memory(response.content)
        if not new_memory:
            logger.warning(
                "dream LLM returned no <memory> block for {} (head={!r})",
                workspace,
                response.content[:200],
            )
            return DreamResult(
                workspace=workspace,
                consumed=0,
                advanced_to=cursor,
                skipped_reason="parse_failed",
            )

        latest_cursor = max(
            (e["cursor"] for e in batch if isinstance(e.get("cursor"), int)),
            default=cursor,
        )
        store.write_memory(new_memory + ("\n" if not new_memory.endswith("\n") else ""))
        store.set_last_dream_cursor(latest_cursor)

        logger.info(
            "dream: consolidated {} entries for {} (cursor {} -> {})",
            len(batch), workspace, cursor, latest_cursor,
        )
        return DreamResult(
            workspace=workspace,
            consumed=len(batch),
            advanced_to=latest_cursor,
        )

    def _format_events(self, entries: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for e in entries:
            ts = e.get("timestamp", "?")
            content = str(e.get("content", "")).strip()
            if len(content) > self._max_event_chars:
                content = content[: self._max_event_chars] + " …(truncated)"
            lines.append(f"[{ts}] (cursor={e.get('cursor')})\n{content}")
        return "\n\n".join(lines)

    @staticmethod
    def _extract_memory(text: str) -> str | None:
        match = _MEMORY_BLOCK_RE.search(text)
        if match:
            body = match.group(1).strip()
            return body or None
        # Tolerate models that ignore the wrapper but still produce a markdown
        # document. Require the canonical heading so we don't write garbage.
        stripped = text.strip()
        if stripped.startswith("# 长期记忆"):
            return stripped
        return None


class DreamScheduler:
    """Periodically consolidate every workspace under ``root``.

    Owns one asyncio task. Failures inside ``consolidate`` are logged and
    do not stop the loop — one bad workspace must not freeze dreaming
    for the rest.
    """

    def __init__(
        self,
        consolidator: DreamConsolidator,
        workspace_root: Path,
        *,
        interval_s: float = 600.0,
        startup_delay_s: float = 30.0,
    ) -> None:
        self._consolidator = consolidator
        self._root = workspace_root
        self._interval_s = max(30.0, float(interval_s))
        self._startup_delay_s = max(0.0, float(startup_delay_s))
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="dream-scheduler")
        logger.info(
            "dream scheduler started (root={}, interval={}s)",
            self._root, self._interval_s,
        )

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _run(self) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=self._startup_delay_s)
            return  # stopped during startup delay
        except asyncio.TimeoutError:
            pass

        while not self._stop.is_set():
            await self._tick()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval_s)
                return  # stopped between ticks
            except asyncio.TimeoutError:
                continue

    async def _tick(self) -> None:
        for ws in self._iter_workspaces():
            if self._stop.is_set():
                return
            try:
                await self._consolidator.consolidate(ws)
            except Exception:
                logger.exception("dream tick failed for {}", ws)

    def _iter_workspaces(self) -> list[Path]:
        if not self._root.exists():
            return []
        out: list[Path] = []
        for channel_dir in self._root.iterdir():
            if not channel_dir.is_dir():
                continue
            for user_dir in channel_dir.iterdir():
                ws = user_dir / "workspace"
                if (ws / ".initialized").exists():
                    out.append(ws)
        return out
