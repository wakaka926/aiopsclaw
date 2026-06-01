"""Per-user audit log.

Every allowed or denied tool call gets one line in
``{users_root}/{uid}/audit.jsonl``. The writer is synchronous file I/O
but called from an async task via :func:`asyncio.to_thread` so the
agent loop never blocks on disk.

Schema:
    {"ts": "...", "user_id": "...", "session_key": "...",
     "tool": "...", "status": "allow"|"deny", "reason": null|"..."}
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AuditLog:
    """Append-only audit writer.

    One instance per worker process. The constructor only needs the
    workspace-root path — per-user directories are created
    lazily on first write.
    """

    def __init__(self, workspace_root: Path) -> None:
        self._root = workspace_root

    def audit_path(self, channel: str, user_id: str) -> Path:
        return self._root / channel / user_id / "workspace" / "audit.jsonl"

    async def record(
        self,
        *,
        user_id: str,
        session_key: str,
        tool: str,
        status: str,
        reason: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        parts = session_key.split(":", 2)
        channel = parts[0] if len(parts) >= 1 else "unknown"
        line = {
            "ts": _utcnow_iso(),
            "user_id": user_id,
            "session_key": session_key,
            "tool": tool,
            "status": status,
            "reason": reason,
        }
        if extra:
            line.update(extra)
        await asyncio.to_thread(self._write_line, channel, user_id, json.dumps(line, ensure_ascii=False))

    def _write_line(self, channel: str, user_id: str, payload: str) -> None:
        path = self.audit_path(channel, user_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(payload + "\n")
