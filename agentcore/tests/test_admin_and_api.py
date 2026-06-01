"""Phase 7.5 admin operations + self-service API tests."""

from __future__ import annotations

import json
from pathlib import Path

import aiohttp
import pytest
from typer.testing import CliRunner

from sagentclaw.agent.tools import default_tool_registry
from sagentclaw.api import APIDeps, create_app
from sagentclaw.cli.commands import app as cli_app
from sagentclaw.session.store import SessionRecord, SessionStore
from sagentclaw.users import admin as admin_ops
from sagentclaw.users.db import create_users_engine, make_session_factory
from sagentclaw.users.identity import IdentityResolver
from sagentclaw.users.permissions import PermissionPolicy
from sagentclaw.users.registry import UserRegistry
from sagentclaw.workspace.resolver import WorkspaceResolver, make_session_key


@pytest.fixture
def user_stack(tmp_path: Path):
    engine = create_users_engine(tmp_path / "users.db")
    factory = make_session_factory(engine)
    registry = UserRegistry(factory)
    resolver = IdentityResolver(factory, registry)
    policy = PermissionPolicy(factory, cache_ttl=0.0)
    return factory, registry, resolver, policy


# -------------------------------------------------------------------- admin_ops


def test_add_and_list_tool_permissions(user_stack, tmp_path: Path) -> None:
    factory, registry, _, _ = user_stack
    registry.get_or_create("u_alice")
    admin_ops.add_tool_permission(factory, "u_alice", "exec", "deny")
    admin_ops.add_tool_permission(factory, "u_alice", "mcp:github/*", "deny")
    rows = admin_ops.list_tool_permissions(factory, "u_alice")
    assert {(r.tool_name, r.effect) for r in rows} == {
        ("exec", "deny"),
        ("mcp:github/*", "deny"),
    }


def test_remove_tool_permission_returns_false_when_absent(user_stack) -> None:
    factory, registry, _, _ = user_stack
    registry.get_or_create("u_alice")
    assert admin_ops.remove_tool_permission(factory, "u_alice", "nope") is False
    admin_ops.add_tool_permission(factory, "u_alice", "exec", "deny")
    assert admin_ops.remove_tool_permission(factory, "u_alice", "exec") is True


def test_add_permission_unknown_user_raises(user_stack) -> None:
    factory, *_ = user_stack
    with pytest.raises(KeyError):
        admin_ops.add_tool_permission(factory, "u_ghost", "exec", "deny")


def test_set_skill_permission_roundtrip(user_stack) -> None:
    factory, registry, _, _ = user_stack
    registry.get_or_create("u_alice")
    admin_ops.set_skill_permission(factory, "u_alice", "weather", False)
    rows = admin_ops.list_skill_permissions(factory, "u_alice")
    assert [(r.skill_name, r.enabled) for r in rows] == [("weather", False)]


def test_invalidate_publisher_fires(user_stack) -> None:
    factory, registry, _, _ = user_stack
    registry.get_or_create("u_alice")
    called: list[str] = []
    admin_ops.add_tool_permission(
        factory, "u_alice", "exec", "deny",
        publish_invalidate=called.append,
    )
    assert called == ["u_alice"]


def test_admin_changes_reflect_on_policy_with_zero_ttl(user_stack) -> None:
    factory, registry, _, policy = user_stack
    registry.get_or_create("u_alice")
    assert policy.can_use_tool("u_alice", "exec") is True
    admin_ops.add_tool_permission(factory, "u_alice", "exec", "deny")
    # cache_ttl=0 means every lookup re-reads; no invalidation needed.
    assert policy.can_use_tool("u_alice", "exec") is False


def test_list_and_close_session_index(user_stack, tmp_path: Path) -> None:
    factory, registry, _, _ = user_stack
    registry.get_or_create("u_alice")
    ws_root = tmp_path / "ws"
    workspace_resolver = WorkspaceResolver(ws_root)
    workspace = workspace_resolver.resolve("web", "u_alice")
    store = SessionStore(
        workspace,
        channel="web", user_id="u_alice",
        session_factory=factory,
    )
    store.save(SessionRecord(
        session_id="s1", user_id="u_alice", channel="web",
        messages=[{"role": "user", "content": "hi"}],
    ))
    rows = admin_ops.list_sessions(factory, "u_alice")
    assert len(rows) == 1
    assert rows[0]["session_key"] == make_session_key("web", "u_alice", "s1")

    ok = admin_ops.close_session(factory, rows[0]["session_key"])
    assert ok is True
    rows = admin_ops.list_sessions(factory, "u_alice")
    assert rows[0]["status"] == "archived"


# -------------------------------------------------------------------- admin CLI


def test_cli_admin_user_create_and_list(tmp_path: Path, monkeypatch) -> None:
    config_path = tmp_path / "config.json"
    users_db = tmp_path / "_users" / "registry.db"
    config_path.write_text(
        json.dumps({
            "workspace_root": str(tmp_path / "ws"),
            "users_db_path": str(users_db),
            "redis_url": "redis://127.0.0.1:6379/0",
        }),
    )
    runner = CliRunner()
    result = runner.invoke(cli_app, [
        "admin", "user", "create", "u_alice",
        "--display-name", "Alice",
        "--config", str(config_path),
    ])
    assert result.exit_code == 0, result.output

    result = runner.invoke(cli_app, [
        "admin", "user", "list", "--config", str(config_path),
    ])
    assert result.exit_code == 0, result.output
    assert "u_alice" in result.output
    assert "Alice" in result.output


def test_cli_admin_perm_add_and_remove(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    users_db = tmp_path / "_users" / "registry.db"
    config_path.write_text(
        json.dumps({
            "workspace_root": str(tmp_path / "ws"),
            "users_db_path": str(users_db),
            "redis_url": "redis://127.0.0.1:6379/0",
        }),
    )
    runner = CliRunner()
    runner.invoke(cli_app, [
        "admin", "user", "create", "u_alice", "--config", str(config_path),
    ])
    result = runner.invoke(cli_app, [
        "admin", "user", "perm", "add", "u_alice",
        "--tool", "exec", "--effect", "deny",
        "--config", str(config_path),
    ])
    assert result.exit_code == 0, result.output

    result = runner.invoke(cli_app, [
        "admin", "user", "perm", "list", "u_alice",
        "--config", str(config_path),
    ])
    assert result.exit_code == 0, result.output
    assert "exec" in result.output
    assert "deny" in result.output


# -------------------------------------------------------------------- self-service API


@pytest.fixture
async def api_server(tmp_path: Path, user_stack, unused_tcp_port):
    factory, registry, resolver, policy = user_stack
    registry.get_or_create("u_alice", display_name="Alice")
    ws_root = tmp_path / "ws"
    workspace_resolver = WorkspaceResolver(ws_root)

    # seed a session for alice on the api channel
    workspace = workspace_resolver.resolve("api", "u_alice")
    store = SessionStore(
        workspace, channel="api", user_id="u_alice", session_factory=factory,
    )
    store.save(SessionRecord(
        session_id="s1", user_id="u_alice", channel="api",
        messages=[
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ],
        title="first chat",
    ))

    # and a session for a different user (must be invisible to alice)
    registry.get_or_create("u_bob")
    workspace_bob = workspace_resolver.resolve("api", "u_bob")
    store_bob = SessionStore(
        workspace_bob, channel="api", user_id="u_bob", session_factory=factory,
    )
    store_bob.save(SessionRecord(
        session_id="bob1", user_id="u_bob", channel="api",
        messages=[{"role": "user", "content": "secret"}],
    ))

    # alice has exec denied
    admin_ops.add_tool_permission(factory, "u_alice", "exec", "deny")

    tool_registry = default_tool_registry(policy=policy)
    deps = APIDeps(
        provider=None,  # no chat in these tests
        model="test",
        tool_registry=tool_registry,
        workspace_resolver=workspace_resolver,
        session_factory=factory,
        user_registry=registry,
        permissions=policy,
        skills=None,
    )
    api_app = create_app(deps)

    runner = aiohttp.web.AppRunner(api_app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", unused_tcp_port)
    await site.start()
    yield f"http://127.0.0.1:{unused_tcp_port}"
    await runner.cleanup()


async def test_api_me_requires_user_header(api_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{api_server}/v1/me") as resp:
            assert resp.status == 401


async def test_api_me_returns_tools_excluding_denied(api_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{api_server}/v1/me",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["user_id"] == "u_alice"
            assert body["display_name"] == "Alice"
            assert "exec" not in body["tools"]
            assert "read_file" in body["tools"]


async def test_api_disabled_user_forbidden(api_server: str, user_stack) -> None:
    _, registry, _, _ = user_stack
    registry.set_status("u_alice", "disabled")
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{api_server}/v1/me",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 403


async def test_api_sessions_isolation(api_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{api_server}/v1/sessions",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            ids = [s["id"] for s in body["data"]]
            assert ids == ["s1"]
            # bob's session must not leak
            keys = [s["session_key"] for s in body["data"]]
            assert all("u_bob" not in k for k in keys)


async def test_api_session_detail_and_messages(api_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{api_server}/v1/sessions/s1",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["title"] == "first chat"
            assert len(body["messages"]) == 2


async def test_api_delete_session(api_server: str, tmp_path: Path, user_stack) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.delete(
            f"{api_server}/v1/sessions/s1",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["deleted"] is True

        # After delete, the session should be gone — list returns no entries
        async with session.get(
            f"{api_server}/v1/sessions",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            ids = [s["id"] for s in body["data"]]
            assert "s1" not in ids

        # And the detail endpoint returns 404
        async with session.get(
            f"{api_server}/v1/sessions/s1",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 404


async def test_api_sessions_cannot_read_other_users_session(api_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        # alice tries bob's session — session_id won't be in her index.
        async with session.get(
            f"{api_server}/v1/sessions/bob1",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 404


async def test_api_tools_endpoint_excludes_denied(api_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{api_server}/v1/me",
            headers={"Authorization": "Bearer u_alice"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert "exec" not in body["tools"]
            assert "read_file" in body["tools"]


# -------------------------------------------------------------------- admin HTTP API


@pytest.fixture
async def admin_server(tmp_path: Path, unused_tcp_port):
    """API server with an admin user (u_admin) and a regular user (u_bob)."""
    engine = create_users_engine(tmp_path / "users.db")
    factory = make_session_factory(engine)
    registry = UserRegistry(factory)
    policy = PermissionPolicy(factory, cache_ttl=0.0)

    registry.get_or_create("u_admin", display_name="Admin")
    registry.set_admin("u_admin", True)
    registry.get_or_create("u_bob", display_name="Bob")

    ws_root = tmp_path / "ws"
    workspace_resolver = WorkspaceResolver(ws_root)
    tool_registry = default_tool_registry(policy=policy)

    deps = APIDeps(
        provider=None,
        model="test",
        tool_registry=tool_registry,
        workspace_resolver=workspace_resolver,
        session_factory=factory,
        user_registry=registry,
        permissions=policy,
        skills=None,
    )
    api_app = create_app(deps)

    runner = aiohttp.web.AppRunner(api_app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", unused_tcp_port)
    await site.start()
    yield f"http://127.0.0.1:{unused_tcp_port}"
    await runner.cleanup()


async def test_admin_list_users_requires_admin(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        # no auth
        async with session.get(f"{admin_server}/v1/admin/users") as resp:
            assert resp.status == 401
        # non-admin user
        async with session.get(
            f"{admin_server}/v1/admin/users",
            headers={"Authorization": "Bearer u_bob"},
        ) as resp:
            assert resp.status == 403


async def test_admin_list_users(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{admin_server}/v1/admin/users",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            ids = [u["user_id"] for u in body]
            assert "u_admin" in ids
            assert "u_bob" in ids
            admin_row = next(u for u in body if u["user_id"] == "u_admin")
            assert admin_row["is_admin"] is True
            bob_row = next(u for u in body if u["user_id"] == "u_bob")
            assert bob_row["is_admin"] is False


async def test_admin_create_user(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{admin_server}/v1/admin/users",
            headers={"Authorization": "Bearer u_admin"},
            json={"user_id": "u_carol", "display_name": "Carol"},
        ) as resp:
            assert resp.status == 201
            body = await resp.json()
            assert body["user_id"] == "u_carol"
            assert body["display_name"] == "Carol"
            assert body["is_admin"] is False

        # idempotent — second call returns 201 with existing record
        async with session.post(
            f"{admin_server}/v1/admin/users",
            headers={"Authorization": "Bearer u_admin"},
            json={"user_id": "u_carol"},
        ) as resp:
            assert resp.status == 201


async def test_admin_get_user_detail(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{admin_server}/v1/admin/users/u_bob",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["user_id"] == "u_bob"
            assert "identities" in body
            assert "sessions" in body
            assert "tool_permissions" in body
            assert "skill_permissions" in body


async def test_admin_get_user_not_found(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{admin_server}/v1/admin/users/u_ghost",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            assert resp.status == 404


async def test_admin_patch_user_status_and_admin(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        # disable bob
        async with session.patch(
            f"{admin_server}/v1/admin/users/u_bob",
            headers={"Authorization": "Bearer u_admin"},
            json={"status": "disabled"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["status"] == "disabled"

        # promote bob to admin
        async with session.patch(
            f"{admin_server}/v1/admin/users/u_bob",
            headers={"Authorization": "Bearer u_admin"},
            json={"is_admin": True, "status": "active"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["is_admin"] is True
            assert body["status"] == "active"


async def test_admin_disable_user(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.delete(
            f"{admin_server}/v1/admin/users/u_bob",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["disabled"] is True
            assert body["user_id"] == "u_bob"


async def test_admin_tool_permissions_crud(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        # list — empty initially
        async with session.get(
            f"{admin_server}/v1/admin/users/u_bob/tools",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            assert resp.status == 200
            assert await resp.json() == []

        # add deny for exec
        async with session.put(
            f"{admin_server}/v1/admin/users/u_bob/tools/exec",
            headers={"Authorization": "Bearer u_admin"},
            json={"effect": "deny"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["effect"] == "deny"

        # list — now has one row
        async with session.get(
            f"{admin_server}/v1/admin/users/u_bob/tools",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            rows = await resp.json()
            assert len(rows) == 1
            assert rows[0]["tool_name"] == "exec"

        # remove
        async with session.delete(
            f"{admin_server}/v1/admin/users/u_bob/tools/exec",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["removed"] is True

        # remove again — removed=False
        async with session.delete(
            f"{admin_server}/v1/admin/users/u_bob/tools/exec",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            body = await resp.json()
            assert body["removed"] is False


async def test_admin_skill_permissions_crud(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        # disable a skill
        async with session.put(
            f"{admin_server}/v1/admin/users/u_bob/skills/weather",
            headers={"Authorization": "Bearer u_admin"},
            json={"enabled": False},
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
            assert body["enabled"] is False

        # list
        async with session.get(
            f"{admin_server}/v1/admin/users/u_bob/skills",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            rows = await resp.json()
            assert any(r["skill_name"] == "weather" and not r["enabled"] for r in rows)

        # delete override
        async with session.delete(
            f"{admin_server}/v1/admin/users/u_bob/skills/weather",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            body = await resp.json()
            assert body["removed"] is True


async def test_admin_list_all_tools(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{admin_server}/v1/admin/tools",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            assert resp.status == 200
            tools = await resp.json()
            names = [t["name"] for t in tools]
            assert "read_file" in names


async def test_admin_list_all_skills_no_skills_loader(admin_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{admin_server}/v1/admin/skills",
            headers={"Authorization": "Bearer u_admin"},
        ) as resp:
            assert resp.status == 200
            assert await resp.json() == []
