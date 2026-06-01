# SAgentClaw SDK 使用指南

SAgentClaw SDK 提供了一个高层编程接口，让外部项目无需搭建 HTTP 服务器或 Redis 总线，就能直接嵌入一个完整的 AI 智能体，包括多代理编排能力。

---

## 目录

- [安装](#安装)
- [快速开始](#快速开始)
- [创建智能体](#创建智能体)
  - [从配置文件创建](#从配置文件创建)
  - [从 Provider 创建](#从-provider-创建)
  - [手动创建](#手动创建)
- [运行智能体](#运行智能体)
  - [普通模式](#普通模式)
  - [流式模式](#流式模式)
  - [多轮会话（持久化）](#多轮会话持久化)
  - [携带上下文（无持久化）](#携带上下文无持久化)
  - [自定义系统提示](#自定义系统提示)
- [多代理编排](#多代理编排)
  - [LLM 自动触发](#llm-自动触发)
  - [程序直接触发](#程序直接触发)
  - [流式事件订阅](#流式事件订阅)
  - [depends_on 依赖关系](#depends_on-依赖关系)
- [Human-in-the-loop](#human-in-the-loop)
- [上下文权限管理](#上下文权限管理)
- [Builder API](#builder-api)
- [自定义工具](#自定义工具)
- [技能系统（Skills）](#技能系统skills)
- [AgentHook 扩展](#agenthook-扩展)
- [RunResult / OrchestratorResult](#runresult--orchestratorresult)
- [完整示例](#完整示例)
- [注意事项](#注意事项)

---

## 安装

```bash
cd agentcore
pip install -e .
```

---

## 快速开始

```python
import asyncio
from sagentclaw.sdk import SAgent

async def main():
    agent = SAgent.from_config("config.json")
    result = await agent.run("今天苏州天气如何？")
    print(result.content)

asyncio.run(main())
```

---

## 创建智能体

### 从配置文件创建

最推荐的方式。自动加载 LLM provider、exec_tool 配置、MCP 服务器等所有设置。

```python
from sagentclaw.sdk import SAgent

agent = SAgent.from_config("config.json")

# 指定工作区和用户
agent = SAgent.from_config(
    "config.json",
    workspace="/data/my_project",
    user_id="liujinlong",
)
```

`from_config` 会自动完成：
- 加载 LLM provider（Anthropic / OpenAI / vLLM / Bedrock 等）
- 按 `exec_tool` 配置初始化 shell 工具（含沙箱、超时、deny 规则）
- 连接 `mcp_servers` 中配置的 MCP 服务器
- 初始化工作区目录和技能加载器
- 创建 `session_factory`（SQLite），启用会话持久化和用户自注册
- 注册 `orchestrate` 工具，启用多代理编排能力

**关闭日志：** 在 `config.json` 中设置 `"logger": false`。

### 从 Provider 创建

```python
from sagentclaw.sdk import SAgent
from sagentclaw.providers.openai_compat_provider import OpenAICompatProvider
from sagentclaw.providers.anthropic_provider import AnthropicProvider

provider = OpenAICompatProvider(
    api_key="EMPTY",
    api_base="http://localhost:11111/v1",
    default_model="qwen36",
)
agent = SAgent.from_provider(provider, workspace="/tmp/ws")
```

### 手动创建

```python
from pathlib import Path
from sagentclaw.sdk import SAgent
from sagentclaw.agent.tools import default_tool_registry

agent = SAgent(
    provider,
    model="qwen36",
    workspace=Path("/data/my_project"),
    registry=default_tool_registry(),
    max_iterations=20,
    user_id="liujinlong",
    restrict_to_workspace=True,
    enable_orchestration=True,   # 启用多代理编排（默认 True）
)
```

---

## 运行智能体

### 普通模式

```python
result = await agent.run("分析这个项目的代码结构")
print(result.content)
print("使用的工具:", result.tools_used)
print("停止原因:", result.stop_reason)
```

### 流式模式

```python
async def on_chunk(delta: str) -> None:
    print(delta, end="", flush=True)

async def on_tool(event: dict) -> None:
    print(f"\n[工具] {event['name']} → {event['phase']}")

result = await agent.run_stream(
    "写一篇关于 AI 的文章",
    on_chunk=on_chunk,
    on_tool=on_tool,
)
```

### 多轮会话（持久化）

`from_config` 创建的 agent 自带 `session_factory`，历史消息自动持久化到 SQLite。

```python
agent = SAgent.from_config("config.json", user_id="alice")

r1 = await agent.run("我叫 Alice，是一名数据工程师", session_key="sdk:alice:main")
r2 = await agent.run("你还记得我的职业吗？", session_key="sdk:alice:main")
# r2.content → "你是一名数据工程师。"
```

### 携带上下文（无持久化）

```python
history = [
    {"role": "user",      "content": "我叫张三"},
    {"role": "assistant", "content": "你好，张三！"},
]
result = await agent.run("你还记得我叫什么吗？", context_messages=history)
```

### 自定义系统提示

```python
result = await agent.run(
    "帮我写一段 Python 代码",
    system_prompt="你是一个专注于 Python 的编程助手，回答简洁直接。",
)
```

---

## 多代理编排

当任务涉及多维度分析、多方案对比或并行调研时，SDK 支持两种触发方式。

### LLM 自动触发

`from_config` 创建的 agent 默认注册了 `orchestrate` 工具。LLM 判断需要并行处理时会自动调用它，对调用方完全透明：

```python
agent = SAgent.from_config("config.json", user_id="alice")

# LLM 会自动决定是否使用多代理
result = await agent.run("从技术、成本、时间三个维度分析这个方案")
print(result.content)  # 包含综合摘要
```

禁用多代理：

```python
agent = agent.with_orchestration(False)
```

### 程序直接触发

不依赖 LLM 决策，直接指定目标和子任务：

```python
from sagentclaw.sdk import SAgent, OrchestratorResult

agent = SAgent.from_config("config.json", user_id="alice")

result = await agent.orchestrate(
    goal="从三个维度分析方案",
    subtasks=[
        {"instruction": "分析技术可行性"},
        {"instruction": "评估成本"},
        {"instruction": "评估时间周期"},
    ],
)

print(result.summary)           # LLM 综合摘要
print(result.facts)             # 已确认事实列表
print(result.conflicts)         # 未解冲突列表
print(result.task_count)        # 子任务数量
```

`orchestrate()` 需要 `session_factory`（`from_config` 自动配置）。

### 流式事件订阅

**方式一：`on_event` 回调**（同步或异步均可）

```python
from sagentclaw.sdk import OrchestratorEvent

received_events = []

result = await agent.orchestrate(
    goal="并行分析",
    subtasks=[
        {"instruction": "分析维度A"},
        {"instruction": "分析维度B"},
    ],
    on_event=lambda e: received_events.append(e),
)
```

**方式二：`orchestrator_events()` 异步生成器**

适合需要在编排运行期间实时处理事件的场景：

```python
import asyncio

async def watch_and_orchestrate():
    session_key = "sdk:alice:my-session"

    # 在后台启动编排
    orch_task = asyncio.create_task(
        agent.orchestrate(
            goal="分析三个维度",
            subtasks=[
                {"instruction": "维度A"},
                {"instruction": "维度B"},
                {"instruction": "维度C"},
            ],
            session_key=session_key,
        )
    )

    # 实时消费事件
    async for event in agent.orchestrator_events(session_key):
        if event.type == "task_tree_updated":
            nodes = event.data["nodes"]
            done = sum(1 for n in nodes if n["status"] == "done")
            print(f"进度: {done}/{len(nodes)}")
        elif event.type == "subagent_status":
            print(f"子代理 {event.data['name']}: {event.data['status']}")
        elif event.type == "orchestrator_completed":
            print("完成！摘要:", event.data["summary"])
            break

    result = await orch_task
    return result
```

**事件类型：**

| type | 说明 |
|------|------|
| `task_tree_updated` | 任务树快照，含所有节点状态 |
| `subagent_status` | 单个子代理状态（completed / error / cancelled） |
| `conflict_detected` | 冲突仲裁结果 |
| `human_gate` | 需要人工介入 |
| `human_gate_resolved` | 人工介入已处理 |
| `orchestrator_completed` | 所有子任务完成，含最终摘要 |

### depends_on 依赖关系

子任务之间可以声明依赖，使用 **0-based 整数索引**：

```python
result = await agent.orchestrate(
    goal="分阶段分析",
    subtasks=[
        {"instruction": "收集数据"},                          # index 0
        {"instruction": "清洗数据", "depends_on": [0]},       # 等待 index 0 完成
        {"instruction": "分析A", "depends_on": [1]},          # 等待 index 1 完成
        {"instruction": "分析B", "depends_on": [1]},          # 与分析A并发
        {"instruction": "综合结论", "depends_on": [2, 3]},    # 等待分析A和B都完成
    ],
)
```

无依赖的子任务自动并发执行，有依赖的等待前置任务完成后才派发。

其他可选字段：
- `priority`（int）：越大越优先派发，默认 0
- `estimated_cost`（int）：预估耗时权重，用于关键路径调度，默认 1

---

## Human-in-the-loop

当 Orchestrator 遇到高风险操作或冲突时，会触发 human_gate 节点。注册处理函数来响应：

```python
from sagentclaw.sdk import SAgent, HumanGateRequest, HumanGateResponse

async def my_gate_handler(request: HumanGateRequest) -> HumanGateResponse:
    print(f"\n需要审批：{request.reason}")
    print(f"当前摘要：{request.current_understanding_summary}")
    print(f"选项：{request.options}")

    answer = input("请选择 [approve/reject]: ").strip()
    resolution = "approved" if answer == "approve" else "rejected"

    return HumanGateResponse(
        gate_id=request.gate_id,
        resolution=resolution,
        message=f"用户选择：{resolution}",
    )

agent = SAgent.from_config("config.json").with_human_gate_handler(my_gate_handler)

result = await agent.orchestrate(
    goal="执行高风险操作",
    subtasks=[{"instruction": "删除旧数据", "node_type": "human_gate"}],
)
```

**HumanGateRequest 字段：**

| 字段 | 类型 | 说明 |
|------|------|------|
| `gate_id` | str | 门控唯一 ID |
| `reason` | str | 触发原因 |
| `goal_summary` | str | 当前任务目标 |
| `current_understanding_summary` | str | 当前已知信息摘要 |
| `options` | list[str] | 可选操作（默认：批准/拒绝/终止任务） |
| `timeout_s` | float | 超时秒数（默认 300） |
| `default_on_timeout` | str | 超时默认行为（默认 "rejected"） |

**HumanGateResponse.resolution 取值：**

| 值 | 说明 |
|----|------|
| `"approved"` | 批准，继续执行 |
| `"rejected"` | 拒绝，标记失败并停止派发 |
| `"modified"` | 修改后执行（配合 `modified_instruction`） |
| `"info_provided"` | 补充信息后继续 |

---

## 上下文权限管理

控制哪些系统提示段对 LLM 可见：

```python
agent = agent.with_context_sections(
    long_term_memory=False,   # 不注入 MEMORY.md
    soul=True,                # 保留 SOUL.md 身份指令
    recent_history=False,     # 不注入历史记录（适合无状态场景）
)
```

**可控制的段：**

| 段名 | 对应文件/内容 | 默认 |
|------|-------------|------|
| `soul` | SOUL.md — 智能体身份指令 | 启用 |
| `user_profile` | USER.md — 用户画像 | 启用 |
| `agent_instructions` | AGENTS.md — 行为指南 | 启用 |
| `tools_guide` | 工具使用说明 | 启用 |
| `long_term_memory` | MEMORY.md — 长期记忆 | 启用 |
| `skills` | 技能列表 | 启用 |
| `recent_history` | history.jsonl 近期历史 | 启用 |

链式调用会合并，不会覆盖：

```python
agent = (
    agent
    .with_context_sections(long_term_memory=False)
    .with_context_sections(recent_history=False)
)
# 等价于 with_context_sections(long_term_memory=False, recent_history=False)
```

---

## Builder API

`with_*` 方法返回新实例，原实例不受影响，支持链式调用：

```python
agent = (
    SAgent.from_config("config.json")
    .with_tool(MyCustomTool())
    .with_workspace("/tmp/project")
    .with_model("claude-opus-4-7")
    .with_user("liujinlong")
    .with_max_iterations(20)
    .with_orchestration(True)
    .with_human_gate_handler(my_gate_handler)
    .with_context_sections(long_term_memory=False)
)
```

| 方法 | 说明 |
|------|------|
| `.with_tool(tool)` | 注册自定义工具 |
| `.with_workspace(path)` | 切换工作区目录 |
| `.with_model(model_id)` | 切换模型 |
| `.with_user(user_id)` | 切换用户身份 |
| `.with_max_iterations(n)` | 调整 ReAct 最大迭代次数 |
| `.with_session_factory(factory)` | 启用会话持久化 |
| `.with_orchestration(enabled)` | 启用/禁用多代理编排 |
| `.with_human_gate_handler(fn)` | 注册 human gate 处理函数 |
| `.with_context_sections(**sections)` | 控制系统提示段可见性 |

---

## 自定义工具

```python
from sagentclaw.agent.tools.base import Tool, tool_parameters
from sagentclaw.agent.tools.schema import StringSchema, tool_parameters_schema

@tool_parameters(tool_parameters_schema(
    city=StringSchema("城市名称"),
    required=["city"],
))
class WeatherTool(Tool):
    @property
    def name(self) -> str:
        return "get_weather"

    @property
    def description(self) -> str:
        return "查询指定城市的天气预报"

    async def execute(self, city: str, **_) -> str:
        return f"{city} 今天：晴，25°C"

agent = SAgent.from_config("config.json").with_tool(WeatherTool())
```

---

## 技能系统（Skills）

在工作区放置技能文件，智能体自动加载：

```
{workspace}/skills/sql-expert/SKILL.md
```

```markdown
---
name: sql-expert
description: SQL 查询优化专家
always: true
---

你是一名资深数据库工程师，擅长 SQL 优化和 Schema 设计。
```

- `always: true`：每次对话都注入系统提示
- `always: false`（默认）：列在可用技能列表中，LLM 按需引用

---

## AgentHook 扩展

```python
from sagentclaw.agent.hook import AgentHook, AgentHookContext

class AuditHook(AgentHook):
    def __init__(self):
        self.log: list[str] = []

    def wants_streaming(self) -> bool:
        return True

    async def before_execute_tools(self, ctx: AgentHookContext) -> None:
        for tc in ctx.tool_calls:
            name = tc.get("function", {}).get("name", "?")
            self.log.append(f"[iter={ctx.iteration}] {name}")

    async def on_stream(self, ctx: AgentHookContext, delta: str) -> None:
        pass  # 实时 token

    async def after_iteration(self, ctx: AgentHookContext) -> None:
        pass

hook = AuditHook()
result = await agent.run("分析代码", hooks=[hook])
print(hook.log)
```

**Hook 生命周期：**

```
before_iteration
    ├─ [LLM 推理] → on_stream(delta) × N → on_stream_end
    ├─ before_execute_tools → [工具执行]
    └─ after_iteration → finalize_content（仅最终回复轮）
```

---

## RunResult / OrchestratorResult

**RunResult**（`run()` / `run_stream()` 返回）：

```python
@dataclass
class RunResult:
    content: str                    # 最终回复文本
    stop_reason: str                # completed / max_iterations / ask_user / error
    tools_used: list[str]           # 本次调用的工具名列表
    messages: list[dict[str, Any]]  # 完整消息历史
```

**OrchestratorResult**（`orchestrate()` 返回）：

```python
@dataclass
class OrchestratorResult:
    goal: str                       # 编排目标
    summary: str                    # LLM 综合摘要
    facts: list[dict]               # 已确认事实 [{content, source, confidence}]
    hypotheses: list[dict]          # 待验证假设
    conflicts: list[dict]           # 未解冲突 [{topic, positions}]
    task_count: int                 # 子任务数量
```

---

## 完整示例

### 示例一：多代理并行分析

```python
import asyncio
from sagentclaw.sdk import SAgent, OrchestratorEvent

async def main():
    agent = SAgent.from_config("config.json", user_id="alice")

    events_log = []

    result = await agent.orchestrate(
        goal="全面评估这个技术方案",
        subtasks=[
            {"instruction": "评估技术可行性，重点关注架构风险"},
            {"instruction": "评估实施成本，包括人力和基础设施"},
            {"instruction": "评估时间周期，给出里程碑计划"},
            {"instruction": "综合三个维度给出最终建议", "depends_on": [0, 1, 2]},
        ],
        on_event=lambda e: events_log.append(f"[{e.type}] {e.data.get('status', '')}"),
    )

    print("=== 综合摘要 ===")
    print(result.summary)
    print(f"\n已确认事实: {len(result.facts)} 条")
    print(f"未解冲突: {len(result.conflicts)} 条")
    print(f"\n事件日志:")
    for log in events_log:
        print(" ", log)

asyncio.run(main())
```

### 示例二：带人工审批的高风险操作

```python
import asyncio
from sagentclaw.sdk import SAgent, HumanGateRequest, HumanGateResponse

async def approval_handler(req: HumanGateRequest) -> HumanGateResponse:
    print(f"\n⚠️  需要审批: {req.reason}")
    print(f"当前状态: {req.current_understanding_summary[:200]}")
    answer = input("批准? [y/N]: ").strip().lower()
    return HumanGateResponse(
        gate_id=req.gate_id,
        resolution="approved" if answer == "y" else "rejected",
    )

async def main():
    agent = (
        SAgent.from_config("config.json", user_id="ops")
        .with_human_gate_handler(approval_handler)
    )

    result = await agent.orchestrate(
        goal="清理生产环境旧数据",
        subtasks=[
            {"instruction": "扫描并列出30天前的过期数据"},
            {"instruction": "等待人工确认删除操作", "node_type": "human_gate",
             "depends_on": [0]},
            {"instruction": "执行删除并生成报告", "depends_on": [1]},
        ],
    )
    print(result.summary)

asyncio.run(main())
```

### 示例三：实时进度监控

```python
import asyncio
from sagentclaw.sdk import SAgent

async def main():
    agent = SAgent.from_config("config.json", user_id="alice")
    session_key = "sdk:alice:monitor-demo"

    orch_task = asyncio.create_task(
        agent.orchestrate(
            goal="调研五个竞品",
            subtasks=[{"instruction": f"调研竞品{i+1}"} for i in range(5)],
            session_key=session_key,
        )
    )

    async for event in agent.orchestrator_events(session_key):
        if event.type == "task_tree_updated":
            nodes = event.data["nodes"]
            done = sum(1 for n in nodes if n["status"] == "done")
            total = len(nodes)
            bar = "█" * done + "░" * (total - done)
            print(f"\r[{bar}] {done}/{total}", end="", flush=True)
        elif event.type == "orchestrator_completed":
            print(f"\n完成！")
            break

    result = await orch_task
    print(result.summary)

asyncio.run(main())
```

### 示例四：上下文权限控制

```python
import asyncio
from sagentclaw.sdk import SAgent

async def main():
    # 无状态模式：禁用记忆和历史，每次都是全新对话
    stateless_agent = (
        SAgent.from_config("config.json")
        .with_context_sections(
            long_term_memory=False,
            recent_history=False,
        )
    )

    result = await stateless_agent.run("你好，介绍一下你自己")
    print(result.content)

asyncio.run(main())
```

---

## 注意事项

- `orchestrate()` 需要 `session_factory`，`from_config` 自动配置；`from_provider` 需手动调用 `.with_session_factory()`
- `depends_on` 使用 **0-based 整数索引**，指向 `subtasks` 列表中的位置
- 子代理的工具集不含 `orchestrate`/`spawn`/`collect`，防止递归编排
- `with_*` 方法返回新实例，原实例不变，适合在不同场景复用同一基础配置
- `from_config` 创建的 agent 有 `session_factory`，`context_messages` 参数被忽略（历史从持久化存储加载）
- 不传 `session_key` 时每次 `run()` / `orchestrate()` 都生成随机 key（无状态单次调用）
- `SAgent` 实例线程安全，可在多个协程并发调用，但每次调用应使用独立的 `session_key`
