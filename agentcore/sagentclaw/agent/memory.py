"""Two-layer memory store.

Layer 1 — ``MEMORY.md``: long-lived facts the agent has decided to keep.
Layer 2 — ``history.jsonl``: append-only event log consumed by Dream /
Consolidator (not implemented in Phase 3; hooks are in place so later
phases can drop those processors in without touching call sites).

Phase 3 scope (docs/实施计划.md):

- Preserve the ``MEMORY.md`` + ``history.jsonl`` files layout.
- Expose a stub ``recall(query, k)`` → ``[]`` so callers can integrate a
  semantic retriever later without a contract change.
- Expose a stub ``index(chunk)`` so writers can hand chunks to the
  (future) vector index as a side-effect of append_history.
- Make the vector-index file location (``workspace/memory/index.sqlite``)
  part of the API so Phase N can land sqlite-vec without moving data.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from loguru import logger

from sagentclaw.utils.path import atomic_write


@dataclass
class MemoryChunk:
    """A retrievable unit. ``source`` identifies the producer
    (e.g. ``"history"``, ``"tool:read_file"``) so the indexer can
    filter later."""

    id: str
    text: str
    source: str
    ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["ts"] = self.ts.isoformat()
        return d


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class MemoryStore:
    """Pure file I/O for per-workspace memory files.

    The store does not own a provider or a session; those belong to the
    consolidator/dream layer built on top. This keeps the class cheap to
    construct — workers instantiate one per ``(channel, user_id)`` on
    demand.
    """

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self.memory_dir = workspace / "memory"
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.memory_file = self.memory_dir / "MEMORY.md"
        self.history_file = self.memory_dir / "history.jsonl"
        self.soul_file = workspace / "SOUL.md"
        self.user_file = workspace / "USER.md"
        self.agents_file = workspace / "AGENTS.md"
        self.tools_file = workspace / "TOOLS.md"
        self.heartbeat_file = workspace / "HEARTBEAT.md"
        self.index_file = self.memory_dir / "index.sqlite"
        self._cursor_file = self.memory_dir / ".cursor"
        self._dream_cursor_file = self.memory_dir / ".dream_cursor"

    # ---- long-term files ---------------------------------------------------

    def read_memory(self) -> str:
        return _read_text(self.memory_file)

    def write_memory(self, content: str) -> None:
        atomic_write(self.memory_file, content)

    def read_soul(self) -> str:
        return _read_text(self.soul_file)

    def read_user(self) -> str:
        return _read_text(self.user_file)

    def read_agents(self) -> str:
        return _read_text(self.agents_file)

    def read_tools(self) -> str:
        return _read_text(self.tools_file)

    def read_heartbeat(self) -> str:
        return _read_text(self.heartbeat_file)

    def get_memory_context(self) -> str:
        content = self.read_memory()
        return f"## Long-term Memory\n{content}" if content.strip() else ""

    # ---- history.jsonl -----------------------------------------------------

    def append_history(self, entry: str, *, metadata: dict[str, Any] | None = None) -> int:
        """Append one entry to history.jsonl. Returns the cursor it was
        assigned (auto-incrementing int)."""
        cursor = self._next_cursor()
        record = {
            "cursor": cursor,
            "timestamp": _utcnow().strftime("%Y-%m-%d %H:%M"),
            "content": entry.rstrip(),
        }
        if metadata:
            record["metadata"] = metadata
        with open(self.history_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._cursor_file.write_text(str(cursor), encoding="utf-8")
        return cursor

    def iter_history(self) -> Iterator[dict[str, Any]]:
        if not self.history_file.exists():
            return iter(())
        with open(self.history_file, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("skipping malformed history line in {}", self.history_file)
                    continue

    def read_unprocessed_history(self, since_cursor: int) -> list[dict[str, Any]]:
        return [e for e in self.iter_history()
                if isinstance(e.get("cursor"), int) and e["cursor"] > since_cursor]

    def get_last_dream_cursor(self) -> int:
        if not self._dream_cursor_file.exists():
            return 0
        try:
            return int(self._dream_cursor_file.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return 0

    def set_last_dream_cursor(self, cursor: int) -> None:
        self._dream_cursor_file.write_text(str(cursor), encoding="utf-8")

    def _next_cursor(self) -> int:
        if self._cursor_file.exists():
            try:
                return int(self._cursor_file.read_text(encoding="utf-8").strip()) + 1
            except (OSError, ValueError):
                pass
        last = 0
        for entry in self.iter_history():
            c = entry.get("cursor")
            if isinstance(c, int) and c > last:
                last = c
        return last + 1

    # ---- semantic retrieval stubs ------------------------------------------
    #
    # Phase 3 returns empty results / no-op writes. Call sites (context
    # builder, consolidator, etc.) should still call through so the later
    # sqlite-vec swap does not need to change them.

    async def recall(self, query: str, k: int = 5) -> list[MemoryChunk]:
        """Retrieve up to *k* chunks semantically similar to *query*.

        Returns [] until Phase N (sqlite-vec) lands. Callers must not
        assume results are non-empty.
        """
        return []

    async def index(self, chunk: MemoryChunk) -> None:
        """Register a chunk for later retrieval. No-op until sqlite-vec
        lands; the chunk API is stable so callers can pre-wire the call
        and keep it even after the retriever turns on."""
        return None


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
