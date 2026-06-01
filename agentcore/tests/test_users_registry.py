"""Tests for UserRegistry CRUD."""

from __future__ import annotations

from pathlib import Path

import pytest

from sagentclaw.users.db import create_users_engine, make_session_factory
from sagentclaw.users.registry import UserRegistry


@pytest.fixture
def registry(tmp_path: Path) -> UserRegistry:
    engine = create_users_engine(tmp_path / "registry.db")
    return UserRegistry(make_session_factory(engine))


def test_get_or_create_is_idempotent(registry: UserRegistry) -> None:
    a = registry.get_or_create("u_1", display_name="Alice")
    b = registry.get_or_create("u_1", display_name="ignored on second call")
    assert a.user_id == b.user_id == "u_1"
    assert a.display_name == "Alice"
    assert b.display_name == "Alice"
    assert a.status == "active"


def test_get_returns_none_for_missing(registry: UserRegistry) -> None:
    assert registry.get("nobody") is None


def test_set_status_updates_row(registry: UserRegistry) -> None:
    registry.get_or_create("u_1")
    updated = registry.set_status("u_1", "disabled")
    assert updated.status == "disabled"
    assert registry.get("u_1").status == "disabled"


def test_set_status_rejects_unknown_value(registry: UserRegistry) -> None:
    registry.get_or_create("u_1")
    with pytest.raises(ValueError):
        registry.set_status("u_1", "weird")


def test_set_status_missing_user_raises(registry: UserRegistry) -> None:
    with pytest.raises(KeyError):
        registry.set_status("nope", "disabled")


def test_set_display_name_can_clear(registry: UserRegistry) -> None:
    registry.get_or_create("u_1", display_name="Alice")
    cleared = registry.set_display_name("u_1", None)
    assert cleared.display_name is None


def test_list_users_filter(registry: UserRegistry) -> None:
    registry.get_or_create("u_1")
    registry.get_or_create("u_2")
    registry.set_status("u_2", "disabled")
    assert {u.user_id for u in registry.list_users()} == {"u_1", "u_2"}
    active = registry.list_users(status="active")
    assert {u.user_id for u in active} == {"u_1"}
