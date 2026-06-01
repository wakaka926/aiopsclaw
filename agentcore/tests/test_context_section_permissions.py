"""Tests for context section on/off control via SkillPermission + SkillsLoader."""

from __future__ import annotations

from pathlib import Path

import pytest

from sagentclaw.users.db import create_users_engine, make_session_factory, session_scope
from sagentclaw.users.invalidation import LocalInvalidationBus
from sagentclaw.users.models import SkillPermission, User
from sagentclaw.users.permissions import PermissionPolicy
from sagentclaw.agent.skills import SkillsLoader
from sagentclaw.agent.context import ContextBuilder, BuildContext


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _make_policy(tmp_path: Path, user_id: str = "u_1"):
    engine = create_users_engine(tmp_path / "registry.db")
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        s.add(User(user_id=user_id))
    bus = LocalInvalidationBus()
    policy = PermissionPolicy(factory, cache_ttl=60.0, invalidation_bus=bus)
    return policy, factory, bus


def _disable_section(factory, user_id: str, section: str) -> None:
    with session_scope(factory) as s:
        s.add(SkillPermission(user_id=user_id, skill_name=f"context:{section}", enabled=False))


# ---------------------------------------------------------------------------
# SkillsLoader.context_section_enabled
# ---------------------------------------------------------------------------

class TestContextSectionEnabled:
    def test_default_enabled_when_no_row(self, tmp_path: Path) -> None:
        policy, _, _ = _make_policy(tmp_path)
        loader = SkillsLoader(policy=policy)
        assert loader.context_section_enabled("u_1", "soul") is True

    def test_disabled_when_row_set_false(self, tmp_path: Path) -> None:
        policy, factory, bus = _make_policy(tmp_path)
        _disable_section(factory, "u_1", "soul")
        bus.publish("u_1")
        loader = SkillsLoader(policy=policy)
        assert loader.context_section_enabled("u_1", "soul") is False

    def test_other_sections_unaffected(self, tmp_path: Path) -> None:
        policy, factory, bus = _make_policy(tmp_path)
        _disable_section(factory, "u_1", "soul")
        bus.publish("u_1")
        loader = SkillsLoader(policy=policy)
        assert loader.context_section_enabled("u_1", "user_profile") is True
        assert loader.context_section_enabled("u_1", "recent_history") is True

    def test_other_users_unaffected(self, tmp_path: Path) -> None:
        policy, factory, bus = _make_policy(tmp_path)
        with session_scope(factory) as s:
            s.add(User(user_id="u_2"))
        _disable_section(factory, "u_1", "soul")
        bus.publish("u_1")
        loader = SkillsLoader(policy=policy)
        assert loader.context_section_enabled("u_1", "soul") is False
        assert loader.context_section_enabled("u_2", "soul") is True

    def test_no_policy_always_enabled(self) -> None:
        loader = SkillsLoader(policy=None)
        assert loader.context_section_enabled("anyone", "soul") is True
        assert loader.context_section_enabled("anyone", "recent_history") is True


# ---------------------------------------------------------------------------
# ContextBuilder integration: disabled sections are absent from system prompt
# ---------------------------------------------------------------------------

def _make_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "SOUL.md").write_text("I am the agent.", encoding="utf-8")
    (ws / "USER.md").write_text("User profile here.", encoding="utf-8")
    (ws / "AGENTS.md").write_text("Agent instructions.", encoding="utf-8")
    (ws / "TOOLS.md").write_text("Tools guide.", encoding="utf-8")
    mem = ws / "memory"
    mem.mkdir()
    (mem / "MEMORY.md").write_text("Long-term memory.", encoding="utf-8")
    return ws


class TestContextBuilderSectionGating:
    def test_all_sections_present_by_default(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        builder = ContextBuilder(ws)
        prompt = builder.build_system_prompt("u_1")
        assert "I am the agent." in prompt
        assert "User profile here." in prompt
        assert "Agent instructions." in prompt
        assert "Tools guide." in prompt
        assert "Long-term memory." in prompt

    def test_soul_section_absent_when_disabled(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        policy, factory, bus = _make_policy(tmp_path)
        _disable_section(factory, "u_1", "soul")
        bus.publish("u_1")
        loader = SkillsLoader(policy=policy)
        builder = ContextBuilder(ws, skills=loader)
        prompt = builder.build_system_prompt("u_1")
        assert "I am the agent." not in prompt
        assert "User profile here." in prompt

    def test_multiple_sections_disabled(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        policy, factory, bus = _make_policy(tmp_path)
        for section in ("soul", "long_term_memory", "recent_history"):
            _disable_section(factory, "u_1", section)
        bus.publish("u_1")
        loader = SkillsLoader(policy=policy)
        builder = ContextBuilder(ws, skills=loader)
        prompt = builder.build_system_prompt("u_1")
        assert "I am the agent." not in prompt
        assert "Long-term memory." not in prompt
        assert "User profile here." in prompt
        assert "Agent instructions." in prompt

    def test_skills_section_disabled(self, tmp_path: Path) -> None:
        ws = _make_workspace(tmp_path)
        skill_dir = ws / "skills" / "demo"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "description: demo skill\n\nDo demo things.", encoding="utf-8"
        )
        policy, factory, bus = _make_policy(tmp_path)
        _disable_section(factory, "u_1", "skills")
        bus.publish("u_1")
        loader = SkillsLoader(workspace=ws, policy=policy)
        builder = ContextBuilder(ws, skills=loader)
        prompt = builder.build_system_prompt("u_1")
        assert "demo" not in prompt
