"""Phase 4 agent tests: loop, tools, permissions, runner, subagent."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sagentclaw.agent.audit import AuditLog
from sagentclaw.agent.context import BuildContext, ContextBuilder
from sagentclaw.agent.loop import AgentRunner, AgentRunSpec
from sagentclaw.agent.runner import RunnerDeps, SessionRunner
from sagentclaw.agent.skills import SkillsLoader
from sagentclaw.agent.subagent import SubagentManager, SubagentRequest
from sagentclaw.agent.tools import (
    AskUserInterrupt,
    PermissionDenied,
    ToolContext,
    default_tool_registry,
)
from sagentclaw.bus.envelope import Envelope
from sagentclaw.providers import MockProvider, ScriptedTurn, ToolCallRequest
from sagentclaw.users.db import create_users_engine, make_session_factory
from sagentclaw.users.identity import IdentityResolver
from sagentclaw.users.models import ToolPermission
from sagentclaw.users.permissions import PermissionPolicy
from sagentclaw.users.registry import UserRegistry
from sagentclaw.workspace.resolver import WorkspaceResolver, make_session_key

# ----------------------------------------------------------------------- fixtures


@pytest.fixture
def user_stack(tmp_path: Path):
    db = tmp_path / "users.db"
    engine = create_users_engine(db)
    factory = make_session_factory(engine)
    registry = UserRegistry(factory)
    resolver = IdentityResolver(factory, registry)
    policy = PermissionPolicy(factory, cache_ttl=0.0)
    return factory, registry, resolver, policy


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "sessions").mkdir()
    (root / "memory").mkdir()
    return root


@pytest.fixture
def tool_ctx(workspace: Path) -> ToolContext:
    return ToolContext(
        workspace=workspace.resolve(),
        user_id="u_test",
        session_key="web:u_test:s1",
    )


# ----------------------------------------------------------------------- tools


@pytest.mark.asyncio
async def test_read_and_write_tool_roundtrip(tool_ctx: ToolContext) -> None:
    reg = default_tool_registry()
    await reg.execute("write_file", {"path": "a.txt", "content": "hello"}, tool_ctx)
    out = await reg.execute("read_file", {"path": "a.txt"}, tool_ctx)
    assert "hello" in out
    assert "1| hello" in out


@pytest.mark.asyncio
async def test_workspace_boundary_rejects_escape(tool_ctx: ToolContext) -> None:
    reg = default_tool_registry()
    out = await reg.execute("read_file", {"path": "../../../etc/passwd"}, tool_ctx)
    assert isinstance(out, str) and "outside allowed directory" in out


@pytest.mark.asyncio
async def test_list_dir_tool(tool_ctx: ToolContext) -> None:
    reg = default_tool_registry()
    (tool_ctx.workspace / "a.txt").write_text("x")
    (tool_ctx.workspace / "sub").mkdir()
    out = await reg.execute("list_dir", {"path": "."}, tool_ctx)
    assert "a.txt" in out
    assert "sub" in out


@pytest.mark.asyncio
async def test_exec_tool_runs_in_workspace(tool_ctx: ToolContext) -> None:
    reg = default_tool_registry()
    result = await reg.execute("exec", {"command": "pwd"}, tool_ctx)
    assert "Exit code: 0" in result
    # The output contains the workspace path
    assert os.path.realpath(str(tool_ctx.workspace)) in os.path.realpath(result.splitlines()[0])


@pytest.mark.asyncio
async def test_ask_user_raises_interrupt(tool_ctx: ToolContext) -> None:
    reg = default_tool_registry()
    with pytest.raises(AskUserInterrupt) as exc:
        await reg.execute("ask_user", {"question": "name?"}, tool_ctx)
    assert exc.value.question == "name?"


# ----------------------------------------------------------------------- permissions


@pytest.mark.asyncio
async def test_tool_registry_hides_denied_tools_from_user(user_stack, tool_ctx) -> None:
    factory, registry, resolver, policy = user_stack
    registry.get_or_create("u_test")
    with policy._factory() as s:  # type: ignore[attr-defined]
        s.add(ToolPermission(user_id="u_test", tool_name="exec", effect="deny"))
        s.commit()

    reg = default_tool_registry(policy=policy)
    schemas = reg.schemas_for_user("u_test")
    names = [s["function"]["name"] for s in schemas]
    assert "exec" not in names
    assert "read_file" in names

    with pytest.raises(PermissionDenied):
        await reg.execute("exec", {"command": "ls"}, tool_ctx)


@pytest.mark.asyncio
async def test_prefix_wildcard_denies_mcp_family(user_stack, tool_ctx) -> None:
    factory, registry, _, policy = user_stack
    registry.get_or_create("u_test")
    with policy._factory() as s:  # type: ignore[attr-defined]
        s.add(ToolPermission(
            user_id="u_test", tool_name="mcp:github/*", effect="deny",
        ))
        s.commit()
    assert not policy.can_use_tool("u_test", "mcp:github/create_issue")
    assert policy.can_use_tool("u_test", "mcp:gitlab/create_issue")


# ----------------------------------------------------------------------- loop


@pytest.mark.asyncio
async def test_single_turn_no_tool(tool_ctx) -> None:
    provider = MockProvider([ScriptedTurn(content="hello back")])
    runner = AgentRunner(provider)
    reg = default_tool_registry()
    result = await runner.run(AgentRunSpec(
        initial_messages=[{"role": "user", "content": "hi"}],
        tools=reg,
        tool_context=tool_ctx,
        model="m",
    ))
    assert result.final_content == "hello back"
    assert result.stop_reason == "completed"


@pytest.mark.asyncio
async def test_multi_turn_with_tool_call(tool_ctx) -> None:
    (tool_ctx.workspace / "note.txt").write_text("secret: 42")
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="read_file", arguments={"path": "note.txt"},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="the note says: secret: 42"),
    ])
    runner = AgentRunner(provider)
    reg = default_tool_registry()
    result = await runner.run(AgentRunSpec(
        initial_messages=[{"role": "user", "content": "read note.txt"}],
        tools=reg,
        tool_context=tool_ctx,
        model="m",
    ))
    assert result.stop_reason == "completed"
    assert result.tools_used == ["read_file"]
    assert result.final_content == "the note says: secret: 42"


@pytest.mark.asyncio
async def test_permission_denied_becomes_soft_tool_result(tool_ctx, user_stack) -> None:
    factory, registry, _, policy = user_stack
    registry.get_or_create("u_test")
    with policy._factory() as s:  # type: ignore[attr-defined]
        s.add(ToolPermission(user_id="u_test", tool_name="exec", effect="deny"))
        s.commit()
    reg = default_tool_registry(policy=policy)

    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="exec", arguments={"command": "ls"},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="I can't run shell commands for you."),
    ])
    runner = AgentRunner(provider)
    result = await runner.run(AgentRunSpec(
        initial_messages=[{"role": "user", "content": "ls"}],
        tools=reg,
        tool_context=tool_ctx,
        model="m",
    ))
    assert result.stop_reason == "completed"
    tool_msg = next(m for m in result.messages if m.get("role") == "tool")
    payload = json.loads(tool_msg["content"])
    assert payload["permission_denied"] is True
    assert payload["tool"] == "exec"
    assert any(e["status"] == "denied" for e in result.tool_events)


@pytest.mark.asyncio
async def test_ask_user_interrupts_loop(tool_ctx) -> None:
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="ask_user", arguments={"question": "which file?"},
            )],
            finish_reason="tool_calls",
        ),
    ])
    runner = AgentRunner(provider)
    reg = default_tool_registry()
    result = await runner.run(AgentRunSpec(
        initial_messages=[{"role": "user", "content": "summarise the file"}],
        tools=reg,
        tool_context=tool_ctx,
        model="m",
    ))
    assert result.stop_reason == "ask_user"
    assert result.final_content == "which file?"


@pytest.mark.asyncio
async def test_checkpoint_callback_receives_phases(tool_ctx) -> None:
    phases: list[str] = []

    async def cb(payload):
        phases.append(payload.get("phase"))

    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="list_dir", arguments={"path": "."},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="done"),
    ])
    runner = AgentRunner(provider)
    reg = default_tool_registry()
    await runner.run(AgentRunSpec(
        initial_messages=[{"role": "user", "content": "look around"}],
        tools=reg,
        tool_context=tool_ctx,
        model="m",
        checkpoint_callback=cb,
    ))
    assert phases == ["awaiting_tools", "tools_completed", "final_response"]


@pytest.mark.asyncio
async def test_audit_log_records_allow_and_deny(tmp_path, tool_ctx, user_stack) -> None:
    factory, registry, _, policy = user_stack
    registry.get_or_create("u_test")
    with policy._factory() as s:  # type: ignore[attr-defined]
        s.add(ToolPermission(user_id="u_test", tool_name="exec", effect="deny"))
        s.commit()

    reg = default_tool_registry(policy=policy)
    audit = AuditLog(tmp_path / "_users")
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[
                ToolCallRequest(id="t1", name="list_dir", arguments={"path": "."}),
            ],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(
            content="",
            tool_calls=[
                ToolCallRequest(id="t2", name="exec", arguments={"command": "ls"}),
            ],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="ok"),
    ])
    runner = AgentRunner(provider)
    await runner.run(AgentRunSpec(
        initial_messages=[{"role": "user", "content": "go"}],
        tools=reg,
        tool_context=tool_ctx,
        model="m",
        audit=audit,
    ))
    log_lines = [
        json.loads(line)
        for line in (tmp_path / "_users" / "web" / "u_test" / "workspace" / "audit.jsonl").read_text().splitlines()
    ]
    assert [line["tool"] for line in log_lines] == ["list_dir", "exec"]
    assert [line["status"] for line in log_lines] == ["allow", "deny"]


# ----------------------------------------------------------------------- context builder


@pytest.mark.asyncio
async def test_context_builder_orders_soul_user_memory_history(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "memory").mkdir(parents=True)
    (ws / "SOUL.md").write_text("I am helpful.")
    (ws / "USER.md").write_text("Likes brevity.")
    (ws / "memory" / "MEMORY.md").write_text("remember: prefer python")
    builder = ContextBuilder(ws)
    msgs = await builder.build_messages(BuildContext(
        history=[{"role": "user", "content": "prior"},
                 {"role": "assistant", "content": "earlier reply"}],
        user_message="what's your take?",
        user_id="u_test",
        channel="web",
        session_id="s1",
    ))
    assert msgs[0]["role"] == "system"
    system = msgs[0]["content"]
    assert "Identity" in system and "User Profile" in system and "Long-term Memory" in system
    assert msgs[-1] == {"role": "user", "content": "what's your take?"}
    assert msgs[-2] == {"role": "assistant", "content": "earlier reply"}


# ----------------------------------------------------------------------- SessionRunner


@pytest.mark.asyncio
async def test_session_runner_single_turn(tmp_path, user_stack) -> None:
    factory, registry, resolver, policy = user_stack
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    workspace_resolver = WorkspaceResolver(ws_root)
    user_id = resolver.resolve("web", "alice")

    provider = MockProvider([ScriptedTurn(content="ack")])
    reg = default_tool_registry(policy=policy)
    runner = SessionRunner(RunnerDeps(
        provider=provider,
        model="m",
        tool_registry=reg,
        workspace_resolver=workspace_resolver,
        session_factory=factory,
    ))
    env = Envelope(
        session_key=make_session_key("web", user_id, "s1"),
        channel="web",
        user_id=user_id,
        payload={"text": "hello"},
    )
    result = await runner.dispatch(env)
    assert result.final_content == "ack"

    # session file persisted, with user + assistant turns
    session_file = workspace_resolver.resolve("web", user_id) / "sessions" / "s1.json"
    data = json.loads(session_file.read_text(encoding="utf-8"))
    roles = [m["role"] for m in data["messages"]]
    assert roles == ["user", "assistant"]


@pytest.mark.asyncio
async def test_session_runner_checkpoints_pending_tool_calls(tmp_path, user_stack) -> None:
    factory, registry, resolver, policy = user_stack
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    workspace_resolver = WorkspaceResolver(ws_root)
    user_id = resolver.resolve("web", "alice")
    workspace = workspace_resolver.resolve("web", user_id)
    (workspace / "note.txt").write_text("shh")

    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="read_file", arguments={"path": "note.txt"},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="note says shh"),
    ])
    reg = default_tool_registry(policy=policy)
    runner = SessionRunner(RunnerDeps(
        provider=provider,
        model="m",
        tool_registry=reg,
        workspace_resolver=workspace_resolver,
        session_factory=factory,
    ))
    env = Envelope(
        session_key=make_session_key("web", user_id, "s1"),
        channel="web",
        user_id=user_id,
        payload={"text": "read my note"},
    )
    result = await runner.dispatch(env)
    assert result.stop_reason == "completed"
    session_file = workspace / "sessions" / "s1.json"
    data = json.loads(session_file.read_text(encoding="utf-8"))
    # The saved session must NOT have pending_tool_calls after completion.
    assert "pending_tool_calls" not in data.get("metadata", {})
    # We should have user, assistant(tool_call), tool, assistant(final).
    roles = [m["role"] for m in data["messages"]]
    assert roles == ["user", "assistant", "tool", "assistant"]


@pytest.mark.asyncio
async def test_session_runner_ask_user_checkpoints(tmp_path, user_stack) -> None:
    factory, registry, resolver, policy = user_stack
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    workspace_resolver = WorkspaceResolver(ws_root)
    user_id = resolver.resolve("web", "alice")

    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="ask_user", arguments={"question": "which file?"},
            )],
            finish_reason="tool_calls",
        ),
    ])
    reg = default_tool_registry(policy=policy)
    runner = SessionRunner(RunnerDeps(
        provider=provider,
        model="m",
        tool_registry=reg,
        workspace_resolver=workspace_resolver,
        session_factory=factory,
    ))
    env = Envelope(
        session_key=make_session_key("web", user_id, "s1"),
        channel="web",
        user_id=user_id,
        payload={"text": "summarise file"},
    )
    result = await runner.dispatch(env)
    assert result.stop_reason == "ask_user"
    assert result.final_content == "which file?"

    ws = workspace_resolver.resolve("web", user_id)
    data = json.loads((ws / "sessions" / "s1.json").read_text())
    assert data["metadata"].get("awaiting_user", {}).get("question") == "which file?"


# ----------------------------------------------------------------------- subagent


@pytest.mark.asyncio
async def test_subagent_inherits_user_and_permissions(tool_ctx, user_stack) -> None:
    factory, registry, _, policy = user_stack
    registry.get_or_create(tool_ctx.user_id)
    with policy._factory() as s:  # type: ignore[attr-defined]
        s.add(ToolPermission(
            user_id=tool_ctx.user_id, tool_name="exec", effect="deny",
        ))
        s.commit()
    reg = default_tool_registry(policy=policy)
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[
                ToolCallRequest(id="t1", name="exec", arguments={"command": "ls"}),
            ],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="can't run shell"),
    ])
    mgr = SubagentManager(provider, model="m", tool_registry=reg)
    result = await mgr.spawn_request(
        SubagentRequest(
            system_prompt="you are a helper",
            user_message="list files",
        ),
        tool_ctx,
    )
    assert result.stop_reason == "completed"
    tool_msg = next(m for m in result.messages if m.get("role") == "tool")
    payload = json.loads(tool_msg["content"])
    assert payload["permission_denied"] is True


# ----------------------------------------------------------------------- skills


def test_skills_loader_lists_workspace_and_builtin(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    skills_dir = ws / "skills"
    (skills_dir / "weather").mkdir(parents=True)
    (skills_dir / "weather" / "SKILL.md").write_text(
        "---\ndescription: fetches the weather\n---\nsteps: ...",
    )
    builtin = tmp_path / "builtin_skills"
    (builtin / "memory").mkdir(parents=True)
    (builtin / "memory" / "SKILL.md").write_text(
        "description: memory management tooling\n",
    )

    loader = SkillsLoader(ws, builtin_dir=builtin)
    all_skills = loader.all_skills()
    names = [s.name for s in all_skills]
    assert set(names) == {"weather", "memory"}
    weather = next(s for s in all_skills if s.name == "weather")
    assert weather.description == "fetches the weather"
