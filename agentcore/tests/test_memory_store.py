"""Phase 3 MemoryStore smoke + contract tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sagentclaw.agent.memory import MemoryChunk, MemoryStore


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


def test_paths_set_up_on_construction(workspace: Path) -> None:
    store = MemoryStore(workspace)
    assert store.memory_dir.exists()
    # files are created lazily — construction must not create them
    assert not store.memory_file.exists()
    assert not store.history_file.exists()
    # index file location is agreed on now, even though sqlite-vec ships later
    assert store.index_file == workspace / "memory" / "index.sqlite"


def test_read_memory_empty_string_when_missing(workspace: Path) -> None:
    store = MemoryStore(workspace)
    assert store.read_memory() == ""
    assert store.get_memory_context() == ""


def test_write_memory_then_context(workspace: Path) -> None:
    store = MemoryStore(workspace)
    store.write_memory("user hates dark mode\n")
    assert store.read_memory() == "user hates dark mode\n"
    assert "user hates dark mode" in store.get_memory_context()
    assert store.get_memory_context().startswith("## Long-term Memory")


def test_write_memory_is_atomic(workspace: Path) -> None:
    store = MemoryStore(workspace)
    store.write_memory("v1")
    store.write_memory("v2")
    assert store.read_memory() == "v2"
    # no tempfile residue
    assert not any(p.name.startswith(".MEMORY.md.") for p in store.memory_dir.iterdir())


def test_append_history_increments_cursor(workspace: Path) -> None:
    store = MemoryStore(workspace)
    c1 = store.append_history("first event")
    c2 = store.append_history("second event")
    assert c1 == 1
    assert c2 == 2
    entries = list(store.iter_history())
    assert [e["content"] for e in entries] == ["first event", "second event"]
    assert [e["cursor"] for e in entries] == [1, 2]


def test_append_history_cursor_survives_restart(workspace: Path) -> None:
    s1 = MemoryStore(workspace)
    s1.append_history("one")
    s1.append_history("two")
    # fresh instance — must pick up cursor from disk, not restart from 1
    s2 = MemoryStore(workspace)
    c = s2.append_history("three")
    assert c == 3


def test_append_history_recovers_if_cursor_file_missing(workspace: Path) -> None:
    s1 = MemoryStore(workspace)
    s1.append_history("one")
    s1.append_history("two")
    s1._cursor_file.unlink()
    s2 = MemoryStore(workspace)
    c = s2.append_history("three")
    assert c == 3


def test_iter_history_skips_garbage_lines(workspace: Path) -> None:
    store = MemoryStore(workspace)
    store.append_history("good")
    with open(store.history_file, "a", encoding="utf-8") as f:
        f.write("{not valid json\n")
    store.append_history("still good")
    contents = [e["content"] for e in store.iter_history()]
    assert contents == ["good", "still good"]


def test_read_unprocessed_history_filters_by_cursor(workspace: Path) -> None:
    store = MemoryStore(workspace)
    store.append_history("a")
    store.append_history("b")
    store.append_history("c")
    assert [e["content"] for e in store.read_unprocessed_history(0)] == ["a", "b", "c"]
    assert [e["content"] for e in store.read_unprocessed_history(2)] == ["c"]
    assert store.read_unprocessed_history(10) == []


def test_append_history_persists_metadata(workspace: Path) -> None:
    store = MemoryStore(workspace)
    store.append_history("hello", metadata={"source": "tool:read_file"})
    line = store.history_file.read_text(encoding="utf-8").splitlines()[0]
    record = json.loads(line)
    assert record["metadata"] == {"source": "tool:read_file"}


def test_dream_cursor_roundtrip(workspace: Path) -> None:
    store = MemoryStore(workspace)
    assert store.get_last_dream_cursor() == 0
    store.set_last_dream_cursor(42)
    assert store.get_last_dream_cursor() == 42


@pytest.mark.asyncio
async def test_recall_stub_returns_empty_list(workspace: Path) -> None:
    store = MemoryStore(workspace)
    assert await store.recall("anything", k=5) == []


@pytest.mark.asyncio
async def test_index_stub_is_noop(workspace: Path) -> None:
    store = MemoryStore(workspace)
    chunk = MemoryChunk(id="c1", text="hello", source="history")
    # Must not raise, must not create index file (sqlite-vec ships later).
    await store.index(chunk)
    assert not store.index_file.exists()


def test_memory_chunk_to_dict_is_json_safe(workspace: Path) -> None:
    chunk = MemoryChunk(id="c1", text="hello", source="history")
    d = chunk.to_dict()
    assert isinstance(d["ts"], str)
    json.dumps(d)  # must be serializable


def test_soul_and_user_readers_default_empty(workspace: Path) -> None:
    store = MemoryStore(workspace)
    assert store.read_soul() == ""
    assert store.read_user() == ""
    (workspace / "SOUL.md").write_text("hello\n", encoding="utf-8")
    assert store.read_soul() == "hello\n"
