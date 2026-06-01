"""Phase 7 end-to-end regression.

Runs the 10 scenarios from docs/实施计划.md Phase 7 against the fully
wired stack (fake Redis + SQLite + workspace on tmp_path):

 1. single-turn happy path
 2. multi-turn with tool calls
 3. ask_user interrupt → next inbound resumes
 4. workspace boundary violation → tool error, not crash
 5. kill worker mid-turn → restart continues
 6. two concurrent users → workspaces isolated
 7. denied tool → permission_denied surfaced, loop continues
 8. auto_register on first inbound → user created, default allow
 9. admin changes permissions → next message reflects change
10. disabled user → rejected at gateway, never reaches loop
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fakeredis import aioredis as fakeredis

from sagentclaw.bus.envelope import Envelope
from sagentclaw.bus.redis_bus import (
    STREAM_INBOUND,
    RedisBus,
    group_inbound,
    stream_outbound,
)
from sagentclaw.channels.base import InboundMessage
from sagentclaw.channels.gateway import InboundGateway
from sagentclaw.cli.gateway import build_gateway_deps as build_worker
from sagentclaw.config.schema import Settings
from sagentclaw.providers import MockProvider, ScriptedTurn, ToolCallRequest
from sagentclaw.users import admin as admin_ops
from sagentclaw.users.asyncio import AsyncIdentityResolver
from sagentclaw.users.db import create_users_engine, make_session_factory
from sagentclaw.users.identity import IdentityResolver
from sagentclaw.users.registry import UserRegistry

# -------------------------------------------------------------------- harness


@pytest.fixture
async def redis_client():
    client = fakeredis.FakeRedis(decode_responses=True)
    yield client
    await client.aclose()


def _settings(tmp_path: Path, *, instance_id: int = 0, instance_count: int = 1) -> Settings:
    return Settings(
        redis_url="redis://localhost:6379/0",
        workspace_root=tmp_path / "ws",
        users_db_path=tmp_path / "_users" / "registry.db",
        default_model="m",
        instance_id=instance_id,
        instance_count=instance_count,
        bus_backend="redis",
    )


def _settings_asyncio(tmp_path: Path) -> Settings:
    return Settings(
        workspace_root=tmp_path / "ws",
        users_db_path=tmp_path / "_users" / "registry.db",
        default_model="m",
        bus_backend="asyncio",
    )


class _Harness:
    """Convenience wrapper: worker + gateway + bus, all sharing fakeredis."""

    def __init__(self, tmp_path: Path, redis_client, provider: MockProvider,
                 auto_register: bool = True) -> None:
        self.settings = _settings(tmp_path)
        self.settings.auto_register_enabled = auto_register
        self.redis = redis_client
        self.bus = RedisBus(redis_client)
        self.provider = provider
        self.worker = build_worker(self.settings, provider, redis_client=redis_client)

        engine = create_users_engine(self.settings.users_db_path)
        self.factory = make_session_factory(engine)
        self.registry = UserRegistry(self.factory)
        self._sync_resolver = IdentityResolver(
            self.factory, self.registry, auto_register=auto_register,
        )
        self.async_resolver = AsyncIdentityResolver(self._sync_resolver)
        self.gateway = InboundGateway(self.bus, self.async_resolver)

    async def start(self) -> asyncio.Task:
        return asyncio.create_task(self.worker.run(), name="worker")

    async def stop(self, task: asyncio.Task) -> None:
        await self.worker.stop()
        try:
            await asyncio.wait_for(task, timeout=5.0)
        except asyncio.TimeoutError:
            task.cancel()

    async def send_inbound(
        self,
        *,
        sender_id: str,
        text: str,
        session_id: str = "s1",
        channel_name: str = "web",
    ):
        from sagentclaw.channels.base import BaseChannel, OutboundMessage

        class _Ch(BaseChannel):
            name = channel_name
            async def send(self, message: OutboundMessage) -> None: ...

        return await self.gateway.publish(
            _Ch(),
            InboundMessage(
                channel=channel_name,
                sender_id=sender_id,
                chat_id=sender_id,
                content=text,
                session_id=session_id,
            ),
        )

    async def wait_outbound(self, *, min_count: int = 1, timeout: float = 3.0) -> list[dict]:
        deadline = asyncio.get_event_loop().time() + timeout
        out: list[dict] = []
        while asyncio.get_event_loop().time() < deadline:
            entries = await self.redis.xrange(stream_outbound("web"))
            out = [{
                "stream_id": eid,
                "envelope": Envelope.from_redis_fields(fields),
            } for eid, fields in entries]
            if len(out) >= min_count:
                return out
            await asyncio.sleep(0.05)
        return out


# -------------------------------------------------------------------- scenarios


async def test_single_turn_happy_path(tmp_path, redis_client):
    provider = MockProvider([ScriptedTurn(content="hello")])
    h = _Harness(tmp_path, redis_client, provider)
    task = await h.start()
    try:
        await h.send_inbound(sender_id="alice", text="hi")
        out = await h.wait_outbound()
        assert len(out) == 1
        assert out[0]["envelope"].payload["text"] == "hello"
    finally:
        await h.stop(task)


async def test_multi_turn_with_tool_call(tmp_path, redis_client):
    # Pre-create workspace note so read_file has something to return.
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="write_file",
                arguments={"path": "note.txt", "content": "hello world"},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t2", name="read_file", arguments={"path": "note.txt"},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="the note says: hello world"),
    ])
    h = _Harness(tmp_path, redis_client, provider)
    task = await h.start()
    try:
        await h.send_inbound(sender_id="alice", text="write then read note")
        out = await h.wait_outbound()
        assert out[0]["envelope"].payload["text"] == "the note says: hello world"
    finally:
        await h.stop(task)


async def test_ask_user_interrupt_then_resume(tmp_path, redis_client):
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="ask_user",
                arguments={"question": "which file do you mean?"},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="okay, summarised note.txt"),
    ])
    h = _Harness(tmp_path, redis_client, provider)
    task = await h.start()
    try:
        await h.send_inbound(sender_id="alice", text="summarise the file")
        out = await h.wait_outbound()
        assert out[0]["envelope"].payload["ask_user"] is True
        assert out[0]["envelope"].payload["text"] == "which file do you mean?"

        # follow-up: user replies, loop continues on next inbound
        await h.send_inbound(sender_id="alice", text="note.txt")
        out = await h.wait_outbound(min_count=2)
        assert out[-1]["envelope"].payload["text"] == "okay, summarised note.txt"
    finally:
        await h.stop(task)


async def test_workspace_boundary_violation_is_recoverable(tmp_path, redis_client):
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="read_file",
                arguments={"path": "../../../etc/passwd"},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="I can't read outside the workspace."),
    ])
    h = _Harness(tmp_path, redis_client, provider)
    task = await h.start()
    try:
        await h.send_inbound(sender_id="alice", text="escape me")
        out = await h.wait_outbound()
        assert out[0]["envelope"].payload["text"] == "I can't read outside the workspace."
    finally:
        await h.stop(task)


async def test_two_users_do_not_cross_contaminate(tmp_path, redis_client):
    provider = MockProvider([
        ScriptedTurn(content="hi alice"),
        ScriptedTurn(content="hi bob"),
    ])
    h = _Harness(tmp_path, redis_client, provider)
    task = await h.start()
    try:
        r1 = await h.send_inbound(sender_id="alice", text="hi")
        r2 = await h.send_inbound(sender_id="bob", text="hi")
        assert r1.user_id != r2.user_id
        out = await h.wait_outbound(min_count=2)
        texts = sorted(entry["envelope"].payload["text"] for entry in out)
        assert texts == ["hi alice", "hi bob"]
        # workspaces are per-user
        ws_alice = (tmp_path / "ws" / "web" / r1.user_id / "workspace")
        ws_bob = (tmp_path / "ws" / "web" / r2.user_id / "workspace")
        assert ws_alice.exists() and ws_bob.exists() and ws_alice != ws_bob
    finally:
        await h.stop(task)


async def test_denied_tool_returns_permission_denied(tmp_path, redis_client):
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="exec", arguments={"command": "ls"},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="Sorry, I'm not allowed to run shell commands."),
    ])
    h = _Harness(tmp_path, redis_client, provider)
    # pre-register + deny
    alice = h._sync_resolver.resolve("web", "alice")
    admin_ops.add_tool_permission(h.factory, alice, "exec", "deny")

    task = await h.start()
    try:
        await h.send_inbound(sender_id="alice", text="list files")
        out = await h.wait_outbound()
        assert "not allowed" in out[0]["envelope"].payload["text"].lower()

        # audit should have a deny entry
        audit_file = tmp_path / "ws" / "web" / alice / "workspace" / "audit.jsonl"
        lines = [json.loads(row) for row in audit_file.read_text().splitlines()]
        deny_lines = [row for row in lines if row["status"] == "deny"]
        assert deny_lines and deny_lines[0]["tool"] == "exec"
    finally:
        await h.stop(task)


async def test_auto_register_on_first_message(tmp_path, redis_client):
    provider = MockProvider([ScriptedTurn(content="welcome, new user")])
    h = _Harness(tmp_path, redis_client, provider)
    task = await h.start()
    try:
        result = await h.send_inbound(sender_id="newbie", text="hi")
        assert result.rejected is None
        # users table has a row
        record = h.registry.get(result.user_id)
        assert record is not None and record.status == "active"
        # no permission rows (default-allow)
        perms = admin_ops.list_tool_permissions(h.factory, result.user_id)
        assert perms == []
        out = await h.wait_outbound()
        assert out[0]["envelope"].payload["text"] == "welcome, new user"
    finally:
        await h.stop(task)


async def test_admin_permission_change_reflected_on_next_message(tmp_path, redis_client):
    provider = MockProvider([
        # turn 1: call exec (allowed)
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="list_dir", arguments={"path": "."},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="ok, listed"),
        # turn 2 (after admin denies list_dir): call should be refused
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t2", name="list_dir", arguments={"path": "."},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="list_dir denied now"),
    ])
    h = _Harness(tmp_path, redis_client, provider)
    task = await h.start()
    try:
        await h.send_inbound(sender_id="alice", text="list")
        out = await h.wait_outbound()
        assert out[0]["envelope"].payload["text"] == "ok, listed"

        alice = h._sync_resolver.resolve("web", "alice")
        admin_ops.add_tool_permission(h.factory, alice, "list_dir", "deny")
        # policy inside the worker uses 30s TTL cache by default; the
        # worker's RedisInvalidationBus listens on bus:control:invalidate.
        from sagentclaw.bus.invalidation import STREAM_CONTROL_INVALIDATE
        await h.redis.xadd(STREAM_CONTROL_INVALIDATE, {"user_id": alice})
        # Give the listener a moment.
        await asyncio.sleep(0.2)

        await h.send_inbound(sender_id="alice", text="list again")
        out = await h.wait_outbound(min_count=2)
        assert out[-1]["envelope"].payload["text"] == "list_dir denied now"
        # The second turn should have emitted a permission_denied event.
        audit_file = tmp_path / "ws" / "web" / alice / "workspace" / "audit.jsonl"
        lines = [json.loads(row) for row in audit_file.read_text().splitlines()]
        assert any(row["status"] == "deny" and row["tool"] == "list_dir" for row in lines)
    finally:
        await h.stop(task)


async def test_disabled_user_is_rejected_at_gateway(tmp_path, redis_client):
    provider = MockProvider([])  # must not be called
    h = _Harness(tmp_path, redis_client, provider)
    # pre-register, then disable
    alice = h._sync_resolver.resolve("web", "alice")
    h.registry.set_status(alice, "disabled")

    task = await h.start()
    try:
        result = await h.send_inbound(sender_id="alice", text="hello")
        assert result.rejected == "disabled"
        # no outbound — loop never saw the message
        await asyncio.sleep(0.2)
        entries = await h.redis.xrange(stream_outbound("web"))
        assert entries == []
    finally:
        await h.stop(task)


async def test_unknown_identity_when_auto_register_off(tmp_path, redis_client):
    provider = MockProvider([])
    h = _Harness(tmp_path, redis_client, provider, auto_register=False)
    task = await h.start()
    try:
        result = await h.send_inbound(sender_id="stranger", text="hi")
        assert result.rejected == "unknown_identity"
        await asyncio.sleep(0.1)
        entries = await h.redis.xrange(stream_outbound("web"))
        assert entries == []
    finally:
        await h.stop(task)


async def test_kill_worker_midflight_and_restart_resumes(tmp_path, redis_client):
    """A consumer reads an envelope but never acks (simulates SIGKILL).
    XAUTOCLAIM on the next worker reclaims it, and the loop re-runs.

    We exercise this at the bus layer to avoid the SQLite fcntl contention
    that a second live worker would introduce against the same users.db.
    """
    from sagentclaw.bus.consumer import ConsumerGroup, make_consumer_name

    bus = RedisBus(redis_client)
    # Seed: publish an envelope; worker A reads but dies.
    await bus.ensure_group(STREAM_INBOUND, group_inbound())
    envelope = Envelope(
        session_key="web:u_ghost:s1",
        channel="web",
        user_id="u_ghost",
        payload={"text": "finish me"},
    )
    await bus.publish(STREAM_INBOUND, envelope)

    # Worker A's consumer reads it directly — never acks.
    consumer_a = make_consumer_name("worker-a")
    delivered_a = await bus.read(
        STREAM_INBOUND, group_inbound(), consumer_a, count=1, block_ms=500,
    )
    assert len(delivered_a) == 1
    assert delivered_a[0].envelope.id == envelope.id
    # Entry is now PEL-pending for consumer_a.
    assert await bus.pending_count(STREAM_INBOUND, group_inbound()) == 1

    # Worker B starts with a fresh consumer name; XAUTOCLAIM hands it the
    # abandoned entry.
    processed: list[Envelope] = []

    async def handler_b(env: Envelope) -> None:
        processed.append(env)

    group_b = ConsumerGroup(
        bus,
        stream=STREAM_INBOUND,
        group=group_inbound(),
        consumer=make_consumer_name("worker-b"),
        handler=handler_b,
        claim_idle_ms=0,
        claim_interval_s=0.0,
    )
    task = asyncio.create_task(group_b.run())
    try:
        for _ in range(20):
            await asyncio.sleep(0.05)
            if processed:
                break
        assert processed, "worker B never reclaimed the abandoned envelope"
        assert processed[0].id == envelope.id
    finally:
        group_b.stop()
        try:
            await asyncio.wait_for(task, timeout=3.0)
        except asyncio.TimeoutError:
            task.cancel()


# -------------------------------------------------------------------- asyncio bus harness


class _AsyncioHarness:
    """Same as _Harness but uses the in-process asyncio bus (no Redis)."""

    def __init__(self, tmp_path: Path, provider: MockProvider,
                 auto_register: bool = True) -> None:
        from sagentclaw.bus.asyncio_bus import AsyncioBus
        from sagentclaw.channels.gateway import InboundGateway

        self.settings = _settings_asyncio(tmp_path)
        self.settings.auto_register_enabled = auto_register
        self.provider = provider
        self.worker = build_worker(self.settings, provider)
        # GatewayDeps.bus is the AsyncioBus instance
        self._bus: AsyncioBus = self.worker.bus  # type: ignore[assignment]

        engine = create_users_engine(self.settings.users_db_path)
        self.factory = make_session_factory(engine)
        self.registry = UserRegistry(self.factory)
        self._sync_resolver = IdentityResolver(
            self.factory, self.registry, auto_register=auto_register,
        )
        self.async_resolver = AsyncIdentityResolver(self._sync_resolver)
        self.gateway = InboundGateway(self._bus, self.async_resolver)

    async def start(self) -> asyncio.Task:
        return asyncio.create_task(self.worker.run(), name="worker-asyncio")

    async def stop(self, task: asyncio.Task) -> None:
        await self.worker.stop()
        try:
            await asyncio.wait_for(task, timeout=5.0)
        except asyncio.TimeoutError:
            task.cancel()

    async def send_inbound(
        self,
        *,
        sender_id: str,
        text: str,
        session_id: str = "s1",
        channel_name: str = "web",
    ):
        from sagentclaw.channels.base import BaseChannel, OutboundMessage

        class _Ch(BaseChannel):
            name = channel_name
            async def send(self, message: OutboundMessage) -> None: ...

        return await self.gateway.publish(
            _Ch(),
            InboundMessage(
                channel=channel_name,
                sender_id=sender_id,
                chat_id=sender_id,
                content=text,
                session_id=session_id,
            ),
        )

    async def wait_outbound(self, *, min_count: int = 1, timeout: float = 3.0) -> list[Envelope]:
        from sagentclaw.bus.redis_bus import stream_outbound
        deadline = asyncio.get_event_loop().time() + timeout
        out: list[Envelope] = []
        stream = stream_outbound("web")
        while asyncio.get_event_loop().time() < deadline:
            q = self._bus._queues.get(stream)
            if q is not None:
                # Drain without blocking
                tmp: list[Envelope] = []
                while True:
                    try:
                        tmp.append(q.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                out.extend(tmp)
            if len(out) >= min_count:
                return out
            await asyncio.sleep(0.05)
        return out


# -------------------------------------------------------------------- asyncio mode scenarios


async def test_asyncio_single_turn_happy_path(tmp_path):
    provider = MockProvider([ScriptedTurn(content="hello asyncio")])
    h = _AsyncioHarness(tmp_path, provider)
    task = await h.start()
    try:
        await h.send_inbound(sender_id="alice", text="hi")
        out = await h.wait_outbound()
        assert len(out) == 1
        assert out[0].payload["text"] == "hello asyncio"
    finally:
        await h.stop(task)


async def test_asyncio_multi_turn_with_tool_call(tmp_path):
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="write_file",
                arguments={"path": "note.txt", "content": "asyncio world"},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="wrote it"),
    ])
    h = _AsyncioHarness(tmp_path, provider)
    task = await h.start()
    try:
        await h.send_inbound(sender_id="alice", text="write note")
        out = await h.wait_outbound()
        assert out[0].payload["text"] == "wrote it"
    finally:
        await h.stop(task)


async def test_asyncio_ask_user_interrupt(tmp_path):
    provider = MockProvider([
        ScriptedTurn(
            content="",
            tool_calls=[ToolCallRequest(
                id="t1", name="ask_user",
                arguments={"question": "which file?"},
            )],
            finish_reason="tool_calls",
        ),
        ScriptedTurn(content="got it"),
    ])
    h = _AsyncioHarness(tmp_path, provider)
    task = await h.start()
    try:
        await h.send_inbound(sender_id="alice", text="summarise")
        out = await h.wait_outbound()
        assert out[0].payload["ask_user"] is True

        await h.send_inbound(sender_id="alice", text="note.txt")
        out2 = await h.wait_outbound(min_count=2)
        assert out2[-1].payload["text"] == "got it"
    finally:
        await h.stop(task)

