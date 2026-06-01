"""AutoCompact: proactive compression of long sessions to reduce token cost.

When a session's message list grows beyond *max_messages*, the oldest messages
are summarised by the LLM and replaced with a compact summary prefix.  The
recent suffix (last *recent_messages* messages) is always kept verbatim so the
model retains full context for the current turn.

Integration points
------------------
- :func:`maybe_compact` — called by ``SessionRunner.dispatch`` before building
  the context.  It mutates ``SessionRecord.messages`` in-place and saves the
  record when compaction actually happens.
- :class:`AutoCompactConfig` — settings block embedded in ``Settings``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from loguru import logger

from sagentclaw.session.store import SessionRecord, SessionStore

if TYPE_CHECKING:
    from sagentclaw.providers import LLMProvider

_COMPACT_PROMPT = """\
你是一个对话历史压缩助手。请将以下对话历史压缩成一段简洁的摘要，保留所有重要信息：
- 用户的主要需求和目标
- 已完成的关键操作和结果
- 重要的决策和约定
- 当前任务的进展状态

对话历史：
{messages}

请输出一段简洁的中文摘要（不超过500字），直接输出摘要内容，不要任何前缀或解释。
"""

_RECENT_SUFFIX = 8  # messages always kept verbatim


def _format_messages_for_summary(messages: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for msg in messages:
        role = msg.get("role", "unknown")
        content = msg.get("content", "")
        if isinstance(content, list):
            # Extract text from content blocks (e.g. Anthropic format)
            parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            content = " ".join(parts)
        if role == "tool":
            content = f"[tool result] {str(content)[:200]}"
        elif role == "assistant" and msg.get("tool_calls"):
            calls = [tc.get("function", {}).get("name", "?") for tc in msg.get("tool_calls", [])]
            content = f"[called tools: {', '.join(calls)}] {content}"
        lines.append(f"{role.upper()}: {str(content)[:400]}")
    return "\n".join(lines)


async def _summarise(
    provider: LLMProvider,
    model: str,
    messages: list[dict[str, Any]],
) -> str | None:
    text = _format_messages_for_summary(messages)
    prompt = _COMPACT_PROMPT.format(messages=text)
    try:
        response = await provider.chat_with_retry(
            messages=[{"role": "user", "content": prompt}],
            model=model,
        )
    except Exception:
        logger.exception("autocompact: LLM summarisation failed")
        return None
    if response.finish_reason == "error" or not response.content:
        logger.warning("autocompact: LLM returned error/empty response")
        return None
    return response.content.strip() or None



async def _compact(
    record: SessionRecord,
    store: SessionStore,
    provider: LLMProvider,
    model: str,
    *,
    max_messages: int,
    recent_messages: int,
) -> SessionRecord:
    msgs = record.messages
    if len(msgs) <= max_messages:
        return record

    # Keep the recent suffix verbatim; summarise everything before it.
    # Use retain_recent_legal_suffix logic inline to get the split point.
    from sagentclaw.session.store import _find_legal_start  # noqa: PLC0415

    suffix = list(msgs[-recent_messages:])
    first_user = next((i for i, m in enumerate(suffix) if m.get("role") == "user"), None)
    if first_user is not None:
        suffix = suffix[first_user:]
    start = _find_legal_start(suffix)
    if start:
        suffix = suffix[start:]

    cut = len(msgs) - len(suffix)
    archive = msgs[:cut]

    if not archive:
        return record

    summary = await _summarise(provider, model, archive)
    if not summary:
        # Summarisation failed — fall back to hard truncation without summary.
        record.messages = suffix
        store.save(record)
        logger.info(
            "autocompact: summarisation failed for session {}, hard-truncated {} -> {} messages",
            record.session_id, len(msgs), len(suffix),
        )
        return record

    summary_msg: dict[str, Any] = {
        "role": "_autocompact_summary",
        "content": summary,
        "_autocompact": True,
        "_compacted_at": datetime.now(timezone.utc).isoformat(),
        "_archived_count": len(archive),
    }

    record.messages = [summary_msg] + suffix
    store.save(record)
    logger.info(
        "autocompact: compacted session {} ({} -> {} messages, archived={})",
        record.session_id,
        len(msgs),
        len(record.messages),
        len(archive),
    )
    return record


@dataclass
class CompactResult:
    session_id: str
    original_count: int
    final_count: int
    skipped: bool = False
    skipped_reason: str | None = None


async def compact_session(
    record: SessionRecord,
    store: SessionStore,
    provider: LLMProvider,
    model: str,
    *,
    max_messages: int,
    recent_messages: int = _RECENT_SUFFIX,
) -> CompactResult:
    """Public entry point for compacting a single session.

    Skips silently when the session is already within budget.
    """
    original = len(record.messages)
    if max_messages <= 0 or original <= max_messages:
        return CompactResult(
            session_id=record.session_id,
            original_count=original,
            final_count=original,
            skipped=True,
            skipped_reason="within_budget",
        )

    record = await _compact(
        record, store, provider, model,
        max_messages=max_messages,
        recent_messages=recent_messages,
    )
    return CompactResult(
        session_id=record.session_id,
        original_count=original,
        final_count=len(record.messages),
    )


class AutoCompactScheduler:
    """Periodically compact all sessions across every workspace.

    Runs only on instance 0 (same convention as DreamScheduler) to avoid
    duplicate sweeps in multi-worker deployments.
    """

    def __init__(
        self,
        provider: LLMProvider,
        model: str,
        workspace_root: Any,  # Path
        session_factory: Any,
        *,
        max_messages: int,
        recent_messages: int = _RECENT_SUFFIX,
        interval_s: float = 300.0,
        startup_delay_s: float = 60.0,
    ) -> None:
        self._provider = provider
        self._model = model
        self._root = workspace_root
        self._session_factory = session_factory
        self._max_messages = max_messages
        self._recent_messages = recent_messages
        self._interval_s = max(30.0, float(interval_s))
        self._startup_delay_s = max(0.0, float(startup_delay_s))
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="autocompact-scheduler")
        logger.info(
            "autocompact scheduler started (root={}, interval={}s, max_messages={})",
            self._root, self._interval_s, self._max_messages,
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
            return
        except asyncio.TimeoutError:
            pass

        while not self._stop.is_set():
            await self._tick()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval_s)
                return
            except asyncio.TimeoutError:
                continue

    async def _tick(self) -> None:
        from pathlib import Path  # noqa: PLC0415

        root = Path(self._root)
        if not root.exists():
            return

        for channel_dir in root.iterdir():
            if not channel_dir.is_dir() or self._stop.is_set():
                continue
            for user_dir in channel_dir.iterdir():
                if not user_dir.is_dir() or self._stop.is_set():
                    continue
                workspace = user_dir / "workspace"
                if not (workspace / ".initialized").exists():
                    continue
                channel = channel_dir.name
                user_id = user_dir.name
                await self._compact_workspace(workspace, channel, user_id)

    async def _compact_workspace(self, workspace: Any, channel: str, user_id: str) -> None:
        from pathlib import Path  # noqa: PLC0415

        from sagentclaw.session.store import SessionStore  # noqa: PLC0415

        store = SessionStore(
            Path(workspace),
            channel=channel,
            user_id=user_id,
            session_factory=self._session_factory,
        )
        for session_id in store.list_ids():
            if self._stop.is_set():
                return
            record = store.load(session_id)
            if record is None or len(record.messages) <= self._max_messages:
                continue
            try:
                result = await compact_session(
                    record, store, self._provider, self._model,
                    max_messages=self._max_messages,
                    recent_messages=self._recent_messages,
                )
                if not result.skipped:
                    logger.info(
                        "autocompact scheduler: {} {} -> {} messages",
                        session_id, result.original_count, result.final_count,
                    )
            except Exception:
                logger.exception("autocompact scheduler: failed for session {}", session_id)


_HANDOFF_PROMPT = """\
你是一个信息提炼助手。以下是一个子代理完成任务后的完整输出。

任务指令：
{instruction}

子代理输出：
{content}

请提取对后续协作代理有决策价值的信息，输出结构化交接摘要，要求：
- 最多200 tokens
- 结论优先，过程从简
- 保留数字、实体、关键判断
- 标注置信度（高/中/低）
- 如果没有有价值的结论，只输出：NULL

直接输出摘要内容，不要任何前缀或解释。
"""


async def summarize_for_handoff(
    provider: "LLMProvider",
    model: str,
    instruction: str,
    content: str,
) -> str | None:
    """Compress a subagent's raw output into a handoff summary.

    Called on the write path before a result enters the ResultQueue.
    Returns None if the content has no decision value (LLM returns NULL
    or the call fails), signalling the caller to skip writing to the
    blackboard.
    """
    if not content or not content.strip():
        return None

    prompt = _HANDOFF_PROMPT.format(
        instruction=instruction[:500],
        content=content[:3000],
    )
    try:
        response = await provider.chat_with_retry(
            messages=[{"role": "user", "content": prompt}],
            model=model,
        )
    except Exception:
        logger.exception("summarize_for_handoff: LLM call failed, returning raw truncation")
        return content[:300]

    result = (response.content or "").strip()
    if not result or result.upper() == "NULL":
        return None
    return result
