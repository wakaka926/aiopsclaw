"""Tests for WorkspaceResolver and session-key helpers."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from sagentclaw.workspace.resolver import (
    WorkspaceResolver,
    WorkspaceViolation,
    make_session_key,
    parse_session_key,
)
from sagentclaw.workspace.templates import TEMPLATES


def test_resolve_creates_workspace_and_templates(tmp_path: Path) -> None:
    r = WorkspaceResolver(tmp_path)
    ws = r.resolve("web", "u_1")
    assert ws == (tmp_path / "web" / "u_1" / "workspace").resolve()
    assert ws.is_dir()
    assert (ws / "memory").is_dir()
    assert (ws / "sessions").is_dir()
    for name in TEMPLATES:
        assert (ws / name).exists()


def test_resolve_is_idempotent_and_does_not_clobber(tmp_path: Path) -> None:
    r = WorkspaceResolver(tmp_path)
    ws = r.resolve("web", "u_1")
    soul = ws / "SOUL.md"
    soul.write_text("custom content", encoding="utf-8")
    r.resolve("web", "u_1")  # second call
    assert soul.read_text(encoding="utf-8") == "custom content"


def test_resolve_isolates_users(tmp_path: Path) -> None:
    r = WorkspaceResolver(tmp_path)
    a = r.resolve("web", "u_1")
    b = r.resolve("web", "u_2")
    c = r.resolve("dingtalk", "u_1")
    assert a != b != c
    for ws in (a, b, c):
        assert ws.is_dir()


def test_check_rejects_path_outside_workspace(tmp_path: Path) -> None:
    r = WorkspaceResolver(tmp_path)
    ws = r.resolve("web", "u_1")
    r.check(ws / "memory" / "MEMORY.md", ws)  # ok
    with pytest.raises(WorkspaceViolation):
        r.check(tmp_path / "web" / "u_2" / "stolen.md", ws)
    with pytest.raises(WorkspaceViolation):
        r.check(Path("/etc/passwd"), ws)


def test_check_rejects_traversal(tmp_path: Path) -> None:
    r = WorkspaceResolver(tmp_path)
    ws = r.resolve("web", "u_1")
    with pytest.raises(WorkspaceViolation):
        r.check(ws / ".." / ".." / "u_2" / "workspace" / "SOUL.md", ws)


def test_concurrent_first_access_is_safe(tmp_path: Path) -> None:
    """Two threads racing on resolve() for the same new workspace must not
    corrupt template files or raise."""
    r = WorkspaceResolver(tmp_path)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            ws = r.resolve("web", "u_new")
            assert (ws / "SOUL.md").read_text(encoding="utf-8") == TEMPLATES["SOUL.md"]
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"concurrent resolve failed: {errors[0]!r}"


def test_make_and_parse_session_key() -> None:
    key = make_session_key("web", "u_1", "sess_42")
    assert key == "web:u_1:sess_42"
    assert parse_session_key(key) == ("web", "u_1", "sess_42")


def test_parse_session_key_allows_colons_in_session_id() -> None:
    # session_id may contain colons (e.g. timestamped IDs); channel + user_id must not.
    key = "web:u_1:sess:with:colons"
    assert parse_session_key(key) == ("web", "u_1", "sess:with:colons")


def test_parse_session_key_rejects_malformed() -> None:
    for bad in ["", "web:u_1", "::x", "web::sess", ":u_1:sess"]:
        with pytest.raises(ValueError):
            parse_session_key(bad)
