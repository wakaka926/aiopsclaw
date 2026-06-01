"""Tests for the Dream memory consolidator (agent/dream.py)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sagentclaw.agent.dream import DreamConsolidator, DreamScheduler
from sagentclaw.agent.memory import MemoryStore


@dataclass
class _FakeResponse:
    content: str
    finish_reason: str = "stop"


class _ScriptedProvider:
    """Records calls and returns canned responses in order."""

    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def chat_with_retry(self, **kwargs: Any) -> _FakeResponse:
        self.calls.append(kwargs)
        if not self._responses:
            return _FakeResponse(content="", finish_reason="error")
        return self._responses.pop(0)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / "memory").mkdir(parents=True)
    return ws


@pytest.mark.asyncio
async def test_consolidator_skips_when_below_threshold(workspace: Path) -> None:
    store = MemoryStore(workspace)
    store.append_history("only one")

    provider = _ScriptedProvider([])  # must not be called
    consolidator = DreamConsolidator(provider, model="m", min_unprocessed=5)
    result = await consolidator.consolidate(workspace)

    assert result.consumed == 0
    assert result.skipped_reason is not None
    assert "not enough" in result.skipped_reason
    assert provider.calls == []
    assert not store.memory_file.exists()


@pytest.mark.asyncio
async def test_consolidator_writes_memory_and_advances_cursor(workspace: Path) -> None:
    store = MemoryStore(workspace)
    for i in range(3):
        store.append_history(f"[USER] hi-{i}\n[ASSISTANT] reply-{i}")

    new_doc = (
        "# 长期记忆\n"
        "## 用户信息\n用户喜欢简短回复。\n"
        "## 首选项\n（暂无）\n"
        "## 项目背景\n（暂无）\n"
        "## 重要提示\n（暂无）\n"
    )
    provider = _ScriptedProvider([
        _FakeResponse(content=f"<memory>\n{new_doc}\n</memory>")
    ])
    consolidator = DreamConsolidator(provider, model="m", min_unprocessed=2)

    result = await consolidator.consolidate(workspace)

    assert result.consumed == 3
    assert result.advanced_to == 3
    assert store.read_memory().strip() == new_doc.strip()
    assert store.get_last_dream_cursor() == 3
    assert len(provider.calls) == 1


@pytest.mark.asyncio
async def test_consolidator_does_not_replay_processed_history(workspace: Path) -> None:
    store = MemoryStore(workspace)
    for i in range(3):
        store.append_history(f"old-{i}")
    store.set_last_dream_cursor(3)
    for i in range(2):
        store.append_history(f"new-{i}")

    captured: list[str] = []

    class _Capture(_ScriptedProvider):
        async def chat_with_retry(self, **kwargs: Any) -> _FakeResponse:
            captured.append(kwargs["messages"][0]["content"])
            return await super().chat_with_retry(**kwargs)

    provider = _Capture([
        _FakeResponse(content="<memory>\n# 长期记忆\n## 用户信息\n更新.\n## 首选项\n（暂无）\n## 项目背景\n（暂无）\n## 重要提示\n（暂无）\n</memory>")
    ])
    consolidator = DreamConsolidator(provider, model="m", min_unprocessed=1)

    await consolidator.consolidate(workspace)

    prompt = captured[0]
    assert "new-0" in prompt and "new-1" in prompt
    assert "old-0" not in prompt
    assert store.get_last_dream_cursor() == 5


@pytest.mark.asyncio
async def test_consolidator_skips_on_unparseable_response(workspace: Path) -> None:
    store = MemoryStore(workspace)
    for i in range(5):
        store.append_history(f"event-{i}")

    provider = _ScriptedProvider([
        _FakeResponse(content="sorry I have no opinion")
    ])
    consolidator = DreamConsolidator(provider, model="m", min_unprocessed=1)

    result = await consolidator.consolidate(workspace)

    assert result.consumed == 0
    assert result.skipped_reason == "parse_failed"
    assert not store.memory_file.exists()
    assert store.get_last_dream_cursor() == 0  # not advanced


@pytest.mark.asyncio
async def test_consolidator_handles_llm_error(workspace: Path) -> None:
    store = MemoryStore(workspace)
    for i in range(5):
        store.append_history(f"event-{i}")

    provider = _ScriptedProvider([
        _FakeResponse(content="boom", finish_reason="error")
    ])
    consolidator = DreamConsolidator(provider, model="m", min_unprocessed=1)

    result = await consolidator.consolidate(workspace)

    assert result.skipped_reason == "llm_error"
    assert store.get_last_dream_cursor() == 0


@pytest.mark.asyncio
async def test_consolidator_caps_batch_size(workspace: Path) -> None:
    store = MemoryStore(workspace)
    for i in range(10):
        store.append_history(f"event-{i}")

    provider = _ScriptedProvider([
        _FakeResponse(content="<memory>\n# 长期记忆\n## 用户信息\nx\n## 首选项\n（暂无）\n## 项目背景\n（暂无）\n## 重要提示\n（暂无）\n</memory>")
    ])
    consolidator = DreamConsolidator(provider, model="m", min_unprocessed=1, max_events_per_run=4)

    result = await consolidator.consolidate(workspace)

    assert result.consumed == 4
    assert result.advanced_to == 4
    # remaining 6 entries are still pending — second run should pick them up
    pending = store.read_unprocessed_history(store.get_last_dream_cursor())
    assert [e["content"] for e in pending] == [f"event-{i}" for i in range(4, 10)]


@pytest.mark.asyncio
async def test_scheduler_iterates_only_initialized_workspaces(tmp_path: Path) -> None:
    root = tmp_path / "root"
    # initialized workspace
    ws_a = root / "web" / "alice" / "workspace"
    (ws_a / "memory").mkdir(parents=True)
    (ws_a / ".initialized").touch()
    # not yet initialized — should be skipped
    ws_b = root / "web" / "bob" / "workspace"
    ws_b.mkdir(parents=True)

    visited: list[Path] = []

    class _Recorder:
        async def consolidate(self, ws: Path):
            visited.append(ws)
            return None

    scheduler = DreamScheduler(
        _Recorder(),  # type: ignore[arg-type]
        root,
        interval_s=30.0,
        startup_delay_s=0.0,
    )
    # Drive a single tick directly without launching the loop.
    await scheduler._tick()
    assert visited == [ws_a]
