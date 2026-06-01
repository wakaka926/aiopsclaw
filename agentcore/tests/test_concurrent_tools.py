"""验证工具并发执行（concurrent_tools）的批处理和并发逻辑。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from sagentclaw.agent.loop import AgentRunner, AgentRunSpec, AgentRunner
from sagentclaw.agent.tools import ToolContext, ToolRegistry
from sagentclaw.agent.tools.base import Tool
from sagentclaw.providers import MockProvider, ScriptedTurn, ToolCallRequest


# ---------------------------------------------------------------------------
# 测试用工具
# ---------------------------------------------------------------------------

class _TimedTool(Tool):
    """记录执行开始/结束时间，用于验证并发。"""

    def __init__(self, tool_name: str, delay: float, log: list[str], read_only: bool = True, exclusive: bool = False):
        self._name = tool_name
        self._delay = delay
        self._log = log
        self._read_only = read_only
        self._exclusive = exclusive

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return f"timed tool {self._name}"

    @property
    def parameters(self) -> dict:
        return {"type": "object", "properties": {}, "required": []}

    @property
    def read_only(self) -> bool:
        return self._read_only

    @property
    def exclusive(self) -> bool:
        return self._exclusive

    async def execute(self, **_: Any) -> str:
        self._log.append(f"start:{self._name}")
        await asyncio.sleep(self._delay)
        self._log.append(f"end:{self._name}")
        return f"result:{self._name}"


def _make_ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(workspace=tmp_path, user_id="u", session_key="x:u:s")


def _make_spec(
    registry: ToolRegistry,
    tool_calls: list[ToolCallRequest],
    provider: MockProvider,
    tmp_path: Path,
    concurrent_tools: bool = True,
) -> AgentRunSpec:
    return AgentRunSpec(
        initial_messages=[{"role": "user", "content": "go"}],
        tools=registry,
        tool_context=_make_ctx(tmp_path),
        model="mock",
        max_iterations=10,
        concurrent_tools=concurrent_tools,
    )


# ---------------------------------------------------------------------------
# 1. 两个只读工具并发执行（时序验证）
# ---------------------------------------------------------------------------

async def test_read_only_tools_run_concurrently(tmp_path: Path) -> None:
    log: list[str] = []
    registry = ToolRegistry()
    registry.register(_TimedTool("read_a", delay=0.05, log=log, read_only=True))
    registry.register(_TimedTool("read_b", delay=0.05, log=log, read_only=True))

    calls = [
        ToolCallRequest(id="c1", name="read_a", arguments={}),
        ToolCallRequest(id="c2", name="read_b", arguments={}),
    ]
    provider = MockProvider([
        ScriptedTurn(tool_calls=calls),
        ScriptedTurn(content="done"),
    ])
    runner = AgentRunner(provider)
    spec = _make_spec(registry, calls, provider, tmp_path, concurrent_tools=True)
    spec.initial_messages = [{"role": "user", "content": "go"}]

    await runner.run(spec)

    # 并发时：两个 start 都在两个 end 之前出现
    assert log.index("start:read_a") < log.index("end:read_b")
    assert log.index("start:read_b") < log.index("end:read_a")


# ---------------------------------------------------------------------------
# 2. 写工具不并发（串行验证）
# ---------------------------------------------------------------------------

async def test_write_tools_run_serially(tmp_path: Path) -> None:
    log: list[str] = []
    registry = ToolRegistry()
    registry.register(_TimedTool("write_a", delay=0.02, log=log, read_only=False))
    registry.register(_TimedTool("write_b", delay=0.02, log=log, read_only=False))

    calls = [
        ToolCallRequest(id="c1", name="write_a", arguments={}),
        ToolCallRequest(id="c2", name="write_b", arguments={}),
    ]
    provider = MockProvider([
        ScriptedTurn(tool_calls=calls),
        ScriptedTurn(content="done"),
    ])
    runner = AgentRunner(provider)
    spec = _make_spec(registry, calls, provider, tmp_path, concurrent_tools=True)

    await runner.run(spec)

    # 串行时：write_a 完全结束后 write_b 才开始
    assert log.index("end:write_a") < log.index("start:write_b")


# ---------------------------------------------------------------------------
# 3. exclusive 工具不并发
# ---------------------------------------------------------------------------

async def test_exclusive_tool_runs_alone(tmp_path: Path) -> None:
    log: list[str] = []
    registry = ToolRegistry()
    registry.register(_TimedTool("read_a", delay=0.02, log=log, read_only=True, exclusive=False))
    registry.register(_TimedTool("exclusive_b", delay=0.02, log=log, read_only=True, exclusive=True))
    registry.register(_TimedTool("read_c", delay=0.02, log=log, read_only=True, exclusive=False))

    calls = [
        ToolCallRequest(id="c1", name="read_a", arguments={}),
        ToolCallRequest(id="c2", name="exclusive_b", arguments={}),
        ToolCallRequest(id="c3", name="read_c", arguments={}),
    ]
    provider = MockProvider([
        ScriptedTurn(tool_calls=calls),
        ScriptedTurn(content="done"),
    ])
    runner = AgentRunner(provider)
    spec = _make_spec(registry, calls, provider, tmp_path, concurrent_tools=True)

    await runner.run(spec)

    # exclusive_b 必须在 read_a 结束后才开始，read_c 在 exclusive_b 结束后才开始
    assert log.index("end:read_a") < log.index("start:exclusive_b")
    assert log.index("end:exclusive_b") < log.index("start:read_c")


# ---------------------------------------------------------------------------
# 4. concurrent_tools=False 时全部串行
# ---------------------------------------------------------------------------

async def test_concurrent_tools_false_forces_serial(tmp_path: Path) -> None:
    log: list[str] = []
    registry = ToolRegistry()
    registry.register(_TimedTool("read_a", delay=0.05, log=log, read_only=True))
    registry.register(_TimedTool("read_b", delay=0.05, log=log, read_only=True))

    calls = [
        ToolCallRequest(id="c1", name="read_a", arguments={}),
        ToolCallRequest(id="c2", name="read_b", arguments={}),
    ]
    provider = MockProvider([
        ScriptedTurn(tool_calls=calls),
        ScriptedTurn(content="done"),
    ])
    runner = AgentRunner(provider)
    spec = _make_spec(registry, calls, provider, tmp_path, concurrent_tools=False)

    await runner.run(spec)

    # 串行时：read_a 完全结束后 read_b 才开始
    assert log.index("end:read_a") < log.index("start:read_b")


# ---------------------------------------------------------------------------
# 5. _partition_batches 批处理逻辑单元测试
# ---------------------------------------------------------------------------

def test_partition_batches_groups_concurrent_safe(tmp_path: Path) -> None:
    log: list[str] = []
    registry = ToolRegistry()
    registry.register(_TimedTool("read_a", delay=0, log=log, read_only=True))
    registry.register(_TimedTool("read_b", delay=0, log=log, read_only=True))
    registry.register(_TimedTool("write_c", delay=0, log=log, read_only=False))
    registry.register(_TimedTool("read_d", delay=0, log=log, read_only=True))

    calls = [
        ToolCallRequest(id="c1", name="read_a", arguments={}),
        ToolCallRequest(id="c2", name="read_b", arguments={}),
        ToolCallRequest(id="c3", name="write_c", arguments={}),
        ToolCallRequest(id="c4", name="read_d", arguments={}),
    ]

    ctx = _make_ctx(tmp_path)
    spec = AgentRunSpec(
        initial_messages=[],
        tools=registry,
        tool_context=ctx,
        model="mock",
        concurrent_tools=True,
    )

    batches = AgentRunner._partition_batches(spec, calls)

    assert len(batches) == 3
    assert [tc.name for tc in batches[0]] == ["read_a", "read_b"]
    assert [tc.name for tc in batches[1]] == ["write_c"]
    assert [tc.name for tc in batches[2]] == ["read_d"]


def test_partition_batches_disabled_returns_singles(tmp_path: Path) -> None:
    log: list[str] = []
    registry = ToolRegistry()
    registry.register(_TimedTool("read_a", delay=0, log=log, read_only=True))
    registry.register(_TimedTool("read_b", delay=0, log=log, read_only=True))

    calls = [
        ToolCallRequest(id="c1", name="read_a", arguments={}),
        ToolCallRequest(id="c2", name="read_b", arguments={}),
    ]
    ctx = _make_ctx(tmp_path)
    spec = AgentRunSpec(
        initial_messages=[],
        tools=registry,
        tool_context=ctx,
        model="mock",
        concurrent_tools=False,
    )

    batches = AgentRunner._partition_batches(spec, calls)

    assert len(batches) == 2
    assert len(batches[0]) == 1
    assert len(batches[1]) == 1


# ---------------------------------------------------------------------------
# 6. 结果顺序与 tool_calls 顺序一致
# ---------------------------------------------------------------------------

async def test_result_order_preserved_in_concurrent_execution(tmp_path: Path) -> None:
    log: list[str] = []
    registry = ToolRegistry()
    registry.register(_TimedTool("slow_a", delay=0.05, log=log, read_only=True))
    registry.register(_TimedTool("fast_b", delay=0.01, log=log, read_only=True))

    calls = [
        ToolCallRequest(id="c1", name="slow_a", arguments={}),
        ToolCallRequest(id="c2", name="fast_b", arguments={}),
    ]
    provider = MockProvider([
        ScriptedTurn(tool_calls=calls),
        ScriptedTurn(content="done"),
    ])
    runner = AgentRunner(provider)
    ctx = _make_ctx(tmp_path)
    spec = AgentRunSpec(
        initial_messages=[{"role": "user", "content": "go"}],
        tools=registry,
        tool_context=ctx,
        model="mock",
        max_iterations=10,
        concurrent_tools=True,
    )

    result = await runner.run(spec)

    # tool 消息顺序应与 calls 顺序一致：slow_a 在前，fast_b 在后
    tool_msgs = [m for m in result.messages if m.get("role") == "tool"]
    assert len(tool_msgs) == 2
    assert tool_msgs[0]["name"] == "slow_a"
    assert tool_msgs[1]["name"] == "fast_b"


# ---------------------------------------------------------------------------
# 7. 配置项从 Settings 正确传递
# ---------------------------------------------------------------------------

def test_concurrent_tools_setting_parsed(tmp_path: Path) -> None:
    import json
    from sagentclaw.config import load_settings

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"concurrent_tools": False}), encoding="utf-8")
    settings = load_settings(cfg)
    assert settings.concurrent_tools is False

    cfg.write_text(json.dumps({"concurrent_tools": True}), encoding="utf-8")
    settings = load_settings(cfg)
    assert settings.concurrent_tools is True
