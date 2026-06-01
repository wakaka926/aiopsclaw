"""Tests for users DB bootstrap: PRAGMAs, tables, and concurrent writes."""

from __future__ import annotations

import threading
from pathlib import Path

from sqlalchemy import inspect, text

from sagentclaw.users.db import create_users_engine, make_session_factory, session_scope
from sagentclaw.users.models import Identity, User


def test_create_all_creates_all_tables(tmp_path: Path) -> None:
    engine = create_users_engine(tmp_path / "registry.db")
    names = set(inspect(engine).get_table_names())
    assert names == {
        "users",
        "identities",
        "tool_permissions",
        "skill_permissions",
        "session_index",
    }


def test_pragmas_applied(tmp_path: Path) -> None:
    engine = create_users_engine(tmp_path / "registry.db")
    with engine.connect() as conn:
        journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar_one()
        foreign_keys = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
        busy_timeout = conn.execute(text("PRAGMA busy_timeout")).scalar_one()
    assert journal_mode.lower() == "wal"
    assert int(foreign_keys) == 1
    assert int(busy_timeout) == 5000


def test_foreign_key_constraint_rejects_orphan_identity(tmp_path: Path) -> None:
    from sqlalchemy.exc import IntegrityError

    engine = create_users_engine(tmp_path / "registry.db")
    factory = make_session_factory(engine)
    try:
        with session_scope(factory) as s:
            s.add(Identity(channel="web", external_id="ghost", user_id="u_missing"))
    except IntegrityError:
        return
    raise AssertionError("expected foreign-key violation, got none")


def test_concurrent_inserts_do_not_deadlock(tmp_path: Path) -> None:
    """WAL + busy_timeout should let N threads insert without 'database is locked'."""
    engine = create_users_engine(tmp_path / "registry.db")
    factory = make_session_factory(engine)
    errors: list[BaseException] = []

    def worker(i: int) -> None:
        try:
            with session_scope(factory) as s:
                s.add(User(user_id=f"u_{i}"))
        except BaseException as exc:  # noqa: BLE001 - record for assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"concurrent inserts failed: {errors[0]!r}"
    with session_scope(factory) as s:
        count = s.query(User).count()
    assert count == 16
