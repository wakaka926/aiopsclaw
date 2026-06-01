"""Minimal session persistence + index maintenance.

Phase 1 scope: establish the contract between the agent runtime and the
session files on disk. The richer ``SessionManager`` (message merging,
image handling, consolidation hooks, token estimation) ports over in
Phase 3/4 when the agent loop actually needs it.

Layout (from Phase 1.2 of docs/实施计划.md)::

    {workspace_root}/{channel}/{user_id}/workspace/sessions/{session_id}.json

Invariants:

- The on-disk JSON file is the source of truth for a session's contents.
- ``session_index`` is a cache: best-effort, rebuildable, never required
  for correctness. ``save()`` does not fail if the index write fails.
- File writes are atomic (tempfile + os.replace) so concurrent readers
  never see a half-written payload.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from loguru import logger
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker

from sagentclaw.users.db import session_scope
from sagentclaw.users.models import SessionIndex
from sagentclaw.utils.path import atomic_write
from sagentclaw.workspace.resolver import make_session_key


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _find_legal_start(messages: list[dict[str, Any]]) -> int:
    """Return the first index where all tool results have a matching assistant call."""
    declared: set[str] = set()
    start = 0
    for i, msg in enumerate(messages):
        role = msg.get("role")
        if role == "assistant":
            for tc in msg.get("tool_calls") or []:
                if isinstance(tc, dict) and tc.get("id"):
                    declared.add(str(tc["id"]))
        elif role == "tool":
            tid = msg.get("tool_call_id")
            if tid and str(tid) not in declared:
                start = i + 1
                declared.clear()
                for prev in messages[start: i + 1]:
                    if prev.get("role") == "assistant":
                        for tc in prev.get("tool_calls") or []:
                            if isinstance(tc, dict) and tc.get("id"):
                                declared.add(str(tc["id"]))
    return start


@dataclass
class SessionRecord:
    """In-memory representation of a session file.

    Kept deliberately flat — structured message objects will land here in
    Phase 3 when the agent loop needs them.
    """

    session_id: str
    user_id: str
    channel: str
    messages: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    created_at: datetime = field(default_factory=_utcnow)
    last_active: datetime = field(default_factory=_utcnow)
    status: str = "active"

    @property
    def session_key(self) -> str:
        return make_session_key(self.channel, self.user_id, self.session_id)

    def retain_recent_legal_suffix(self, max_messages: int) -> None:
        """Trim messages to a legal recent suffix of at most *max_messages*.

        "Legal" means the retained slice never starts with an orphan tool
        result (a tool message whose assistant tool_call is not in the slice).
        """
        if max_messages <= 0:
            self.messages = []
            return
        if len(self.messages) <= max_messages:
            return

        retained = list(self.messages[-max_messages:])

        # Prefer starting at a user turn.
        first_user = next((i for i, m in enumerate(retained) if m.get("role") == "user"), None)
        if first_user is not None:
            retained = retained[first_user:]
        else:
            latest_user = next(
                (i for i in range(len(self.messages) - 1, -1, -1)
                 if self.messages[i].get("role") == "user"),
                None,
            )
            if latest_user is not None:
                retained = list(self.messages[latest_user: latest_user + max_messages])

        # Drop orphan tool results at the front.
        start = _find_legal_start(retained)
        if start:
            retained = retained[start:]

        # Hard-cap guarantee.
        if len(retained) > max_messages:
            retained = retained[-max_messages:]
            start = _find_legal_start(retained)
            if start:
                retained = retained[start:]

        self.messages = retained

    def to_json(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "channel": self.channel,
            "messages": self.messages,
            "metadata": self.metadata,
            "title": self.title,
            "created_at": self.created_at.isoformat(),
            "last_active": self.last_active.isoformat(),
            "status": self.status,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "SessionRecord":
        return cls(
            session_id=data["session_id"],
            user_id=data["user_id"],
            channel=data["channel"],
            messages=data.get("messages", []),
            metadata=data.get("metadata", {}),
            title=data.get("title"),
            created_at=_parse_ts(data.get("created_at")),
            last_active=_parse_ts(data.get("last_active")),
            status=data.get("status", "active"),
        )


def _parse_ts(raw: Any) -> datetime:
    if isinstance(raw, datetime):
        return raw
    if isinstance(raw, str):
        return datetime.fromisoformat(raw)
    return _utcnow()


def _derive_title(messages: list[dict[str, Any]]) -> str | None:
    """First user message, truncated. Titles are cosmetic — any failure
    to derive one just leaves the field null."""
    for msg in messages:
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        text = content if isinstance(content, str) else None
        if text:
            trimmed = text.strip().replace("\n", " ")
            return (trimmed[:40] + "…") if len(trimmed) > 40 else trimmed
    return None


class SessionStore:
    """Persistence for a single user's sessions within one workspace.

    Each ``(channel, user_id)`` has exactly one SessionStore per worker
    process — sharing is handled at the lane layer above.
    """

    def __init__(
        self,
        workspace: Path,
        *,
        channel: str,
        user_id: str,
        session_factory: sessionmaker[OrmSession] | None = None,
    ) -> None:
        self._sessions_dir = workspace / "sessions"
        self._sessions_dir.mkdir(parents=True, exist_ok=True)
        self._channel = channel
        self._user_id = user_id
        self._db_factory = session_factory

    def load(self, session_id: str) -> SessionRecord | None:
        path = self._path_for(session_id)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            logger.warning("session file is corrupt, treating as missing: {}", path)
            return None
        return SessionRecord.from_json(data)

    def save(self, record: SessionRecord) -> None:
        assert record.channel == self._channel and record.user_id == self._user_id, (
            "session record does not match this store's (channel, user_id)"
        )
        record.last_active = _utcnow()
        if record.title is None:
            record.title = _derive_title(record.messages)
        self._atomic_write(record)
        self._update_index(record)

    def delete(self, session_id: str) -> bool:
        path = self._path_for(session_id)
        if not path.exists():
            return False
        path.unlink()
        self._remove_index(session_id)
        return True

    def archive(self, session_id: str) -> bool:
        """Soft-delete: flip status to archived, keep file + index row."""
        record = self.load(session_id)
        if record is None:
            return False
        record.status = "archived"
        self.save(record)
        return True

    def list_ids(self) -> list[str]:
        return sorted(p.stem for p in self._sessions_dir.glob("*.json"))

    def _path_for(self, session_id: str) -> Path:
        return self._sessions_dir / f"{session_id}.json"

    def _atomic_write(self, record: SessionRecord) -> None:
        path = self._path_for(record.session_id)
        payload = json.dumps(record.to_json(), ensure_ascii=False, indent=2)
        atomic_write(path, payload)

    def _update_index(self, record: SessionRecord) -> None:
        if self._db_factory is None:
            return
        try:
            with session_scope(self._db_factory) as s:
                row = s.get(SessionIndex, record.session_key)
                if row is None:
                    s.add(
                        SessionIndex(
                            session_key=record.session_key,
                            user_id=record.user_id,
                            channel=record.channel,
                            title=record.title,
                            status=record.status,
                            created_at=record.created_at,
                            last_active=record.last_active,
                        )
                    )
                else:
                    row.title = record.title
                    row.status = record.status
                    row.last_active = record.last_active
        except Exception as exc:  # index is best-effort
            logger.warning(
                "session_index update failed for {}: {}", record.session_key, exc
            )

    def _remove_index(self, session_id: str) -> None:
        if self._db_factory is None:
            return
        key = make_session_key(self._channel, self._user_id, session_id)
        try:
            with session_scope(self._db_factory) as s:
                row = s.get(SessionIndex, key)
                if row is not None:
                    s.delete(row)
        except Exception as exc:
            logger.warning("session_index remove failed for {}: {}", key, exc)


def rebuild_index(
    workspace_root: Path,
    session_factory: sessionmaker[OrmSession],
) -> int:
    """Rescan the workspace tree and rebuild the session_index table.

    Safe to run at any time. Existing rows for sessions whose files are
    gone are removed; rows for files that exist are upserted. Returns
    the number of session files discovered.
    """
    found: dict[str, SessionRecord] = {}
    pattern = workspace_root / "*" / "*" / "workspace" / "sessions" / "*.json"
    for path in workspace_root.glob(str(pattern.relative_to(workspace_root))):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            record = SessionRecord.from_json(data)
        except (OSError, json.JSONDecodeError, KeyError) as exc:
            logger.warning("skipping unreadable session file {}: {}", path, exc)
            continue
        found[record.session_key] = record

    with session_scope(session_factory) as s:
        existing = {row.session_key: row for row in s.query(SessionIndex).all()}
        for key, row in existing.items():
            if key not in found:
                s.delete(row)
        for key, record in found.items():
            row = existing.get(key)
            if row is None:
                s.add(
                    SessionIndex(
                        session_key=key,
                        user_id=record.user_id,
                        channel=record.channel,
                        title=record.title,
                        status=record.status,
                        created_at=record.created_at,
                        last_active=record.last_active,
                    )
                )
            else:
                row.title = record.title
                row.status = record.status
                row.last_active = record.last_active

    logger.info("session_index rebuilt from {} files", len(found))
    return len(found)
