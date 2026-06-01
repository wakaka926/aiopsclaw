"""Tests for PermissionPolicy: deny rules, wildcards, skills, cache/invalidation."""

from __future__ import annotations

from pathlib import Path

import pytest

from sagentclaw.users.db import create_users_engine, make_session_factory, session_scope
from sagentclaw.users.invalidation import LocalInvalidationBus
from sagentclaw.users.models import SkillPermission, ToolPermission, User
from sagentclaw.users.permissions import PermissionPolicy


@pytest.fixture
def policy(tmp_path: Path):
    engine = create_users_engine(tmp_path / "registry.db")
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        s.add(User(user_id="u_1"))
    bus = LocalInvalidationBus()
    return PermissionPolicy(factory, cache_ttl=60.0, invalidation_bus=bus), factory, bus


def _add_tool(factory, user_id, tool_name, effect) -> None:
    with session_scope(factory) as s:
        s.add(ToolPermission(user_id=user_id, tool_name=tool_name, effect=effect))


def _add_skill(factory, user_id, skill_name, enabled) -> None:
    with session_scope(factory) as s:
        s.add(SkillPermission(user_id=user_id, skill_name=skill_name, enabled=enabled))


def test_default_allow_when_no_rows(policy) -> None:
    p, _, _ = policy
    assert p.can_use_tool("u_1", "shell") is True
    assert p.can_use_tool("u_1", "web_search") is True


def test_exact_deny_blocks(policy) -> None:
    p, factory, bus = policy
    _add_tool(factory, "u_1", "shell", "deny")
    bus.publish("u_1")  # invalidate stale cache
    assert p.can_use_tool("u_1", "shell") is False
    assert p.can_use_tool("u_1", "web_search") is True


def test_prefix_wildcard_deny_blocks_matching_tools(policy) -> None:
    p, factory, bus = policy
    _add_tool(factory, "u_1", "mcp:github/*", "deny")
    bus.publish("u_1")
    assert p.can_use_tool("u_1", "mcp:github/create_issue") is False
    assert p.can_use_tool("u_1", "mcp:github/list_prs") is False
    assert p.can_use_tool("u_1", "mcp:slack/post") is True


def test_other_users_unaffected(policy) -> None:
    p, factory, _ = policy
    with session_scope(factory) as s:
        s.add(User(user_id="u_2"))
    _add_tool(factory, "u_1", "shell", "deny")
    assert p.can_use_tool("u_1", "shell") is False
    assert p.can_use_tool("u_2", "shell") is True


def test_enabled_skills_removes_disabled(policy) -> None:
    p, factory, _ = policy
    _add_skill(factory, "u_1", "shell-advanced", enabled=False)
    all_skills = {"summarize", "weather", "shell-advanced"}
    assert p.enabled_skills("u_1", all_skills) == {"summarize", "weather"}


def test_cache_hides_db_change_until_invalidated(policy) -> None:
    p, factory, bus = policy
    assert p.can_use_tool("u_1", "shell") is True  # prime cache
    _add_tool(factory, "u_1", "shell", "deny")
    assert p.can_use_tool("u_1", "shell") is True  # stale by design
    bus.publish("u_1")
    assert p.can_use_tool("u_1", "shell") is False


def test_cache_ttl_expiry(tmp_path: Path) -> None:
    engine = create_users_engine(tmp_path / "registry.db")
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        s.add(User(user_id="u_1"))
    p = PermissionPolicy(factory, cache_ttl=0.0)  # no caching
    assert p.can_use_tool("u_1", "shell") is True
    _add_tool(factory, "u_1", "shell", "deny")
    assert p.can_use_tool("u_1", "shell") is False
