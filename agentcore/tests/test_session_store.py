"""Tests for SessionStore and rebuild_index."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sagentclaw.session.store import SessionRecord, SessionStore, rebuild_index
from sagentclaw.users.db import create_users_engine, make_session_factory, session_scope
from sagentclaw.users.models import SessionIndex, User
from sagentclaw.workspace.resolver import WorkspaceResolver


@pytest.fixture
def setup(tmp_path: Path):
    engine = create_users_engine(tmp_path / "registry.db")
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        s.add(User(user_id="u_1"))
        s.add(User(user_id="u_2"))
    resolver = WorkspaceResolver(tmp_path / "workspaces")
    return resolver, factory


def _new_record(session_id: str = "s_1", **kw) -> SessionRecord:
    return SessionRecord(
        session_id=session_id,
        user_id=kw.get("user_id", "u_1"),
        channel=kw.get("channel", "web"),
        messages=kw.get("messages", []),
    )


def test_save_and_load_roundtrip(setup) -> None:
    resolver, factory = setup
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=factory)

    record = _new_record(messages=[{"role": "user", "content": "hi there"}])
    store.save(record)

    loaded = store.load("s_1")
    assert loaded is not None
    assert loaded.messages == [{"role": "user", "content": "hi there"}]
    assert loaded.title == "hi there"
    assert loaded.status == "active"


def test_load_missing_returns_none(setup) -> None:
    resolver, factory = setup
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=factory)
    assert store.load("nope") is None


def test_save_updates_session_index(setup) -> None:
    resolver, factory = setup
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=factory)
    store.save(_new_record(messages=[{"role": "user", "content": "first"}]))

    with session_scope(factory) as s:
        rows = s.query(SessionIndex).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.session_key == "web:u_1:s_1"
        assert row.user_id == "u_1"
        assert row.title == "first"
        assert row.status == "active"


def test_save_without_db_is_still_ok(tmp_path: Path) -> None:
    resolver = WorkspaceResolver(tmp_path / "workspaces")
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=None)
    store.save(_new_record())
    assert store.load("s_1") is not None


def test_session_index_failure_does_not_break_save(setup, monkeypatch) -> None:
    resolver, factory = setup
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=factory)

    # Break the DB write path. The file on disk must still be saved.
    import sagentclaw.session.store as store_mod

    def boom(*args, **kwargs):  # noqa: ANN001,ANN202
        raise RuntimeError("db is on fire")

    monkeypatch.setattr(store_mod, "session_scope", boom)
    store.save(_new_record(messages=[{"role": "user", "content": "survives"}]))
    assert store.load("s_1") is not None


def test_delete_removes_file_and_index(setup) -> None:
    resolver, factory = setup
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=factory)
    store.save(_new_record())
    assert store.delete("s_1") is True
    assert store.load("s_1") is None
    with session_scope(factory) as s:
        assert s.query(SessionIndex).count() == 0


def test_archive_flips_status(setup) -> None:
    resolver, factory = setup
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=factory)
    store.save(_new_record())

    assert store.archive("s_1") is True
    loaded = store.load("s_1")
    assert loaded is not None
    assert loaded.status == "archived"
    with session_scope(factory) as s:
        row = s.get(SessionIndex, "web:u_1:s_1")
        assert row is not None
        assert row.status == "archived"


def test_atomic_write_does_not_corrupt_existing_on_tempfile_failure(setup, monkeypatch) -> None:
    resolver, factory = setup
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=factory)
    store.save(_new_record(messages=[{"role": "user", "content": "original"}]))

    import sagentclaw.utils.path as path_mod

    original_replace = path_mod.os.replace

    def failing_replace(src, dst):
        raise OSError("replace failed mid-flight")

    monkeypatch.setattr(path_mod.os, "replace", failing_replace)
    with pytest.raises(OSError):
        store.save(_new_record(messages=[{"role": "user", "content": "new attempt"}]))

    monkeypatch.setattr(path_mod.os, "replace", original_replace)
    loaded = store.load("s_1")
    assert loaded is not None
    assert loaded.messages[0]["content"] == "original"


def test_rebuild_index_reconstructs_from_disk(setup) -> None:
    resolver, factory = setup
    for user_id in ("u_1", "u_2"):
        ws = resolver.resolve("web", user_id)
        store = SessionStore(ws, channel="web", user_id=user_id, session_factory=factory)
        store.save(_new_record(session_id="s_a", user_id=user_id))
        store.save(_new_record(session_id="s_b", user_id=user_id))

    # wipe the index but leave session files
    with session_scope(factory) as s:
        s.query(SessionIndex).delete()

    count = rebuild_index(resolver.resolve("web", "u_1").parents[2], factory)
    assert count == 4
    with session_scope(factory) as s:
        keys = {row.session_key for row in s.query(SessionIndex).all()}
    assert keys == {
        "web:u_1:s_a",
        "web:u_1:s_b",
        "web:u_2:s_a",
        "web:u_2:s_b",
    }


def test_rebuild_index_prunes_stale_rows(setup) -> None:
    resolver, factory = setup
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=factory)
    store.save(_new_record())

    # inject a stale row whose file doesn't exist
    with session_scope(factory) as s:
        s.add(
            SessionIndex(
                session_key="web:u_1:gone",
                user_id="u_1",
                channel="web",
                status="active",
            )
        )

    rebuild_index(ws.parents[2], factory)
    with session_scope(factory) as s:
        keys = {row.session_key for row in s.query(SessionIndex).all()}
    assert keys == {"web:u_1:s_1"}


def test_corrupt_file_is_treated_as_missing(setup) -> None:
    resolver, factory = setup
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=factory)
    (ws / "sessions" / "broken.json").write_text("{ not json", encoding="utf-8")
    assert store.load("broken") is None


def test_session_file_is_truth_of_disk_contents(setup) -> None:
    resolver, factory = setup
    ws = resolver.resolve("web", "u_1")
    store = SessionStore(ws, channel="web", user_id="u_1", session_factory=factory)
    store.save(_new_record(messages=[{"role": "user", "content": "hi"}]))

    raw = json.loads((ws / "sessions" / "s_1.json").read_text(encoding="utf-8"))
    assert raw["session_id"] == "s_1"
    assert raw["channel"] == "web"
    assert raw["user_id"] == "u_1"
    assert raw["messages"][0]["content"] == "hi"
