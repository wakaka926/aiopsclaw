# SAgentClaw

轻量级、开源的企业 AI 智能体框架。围绕一个精简的 ReAct 循环构建：接收消息 → 调用 LLM → 执行工具 → 管理记忆 → 循环。附带 React/TypeScript WebUI 和管理后台。

---

## 目录

- [架构概览](#架构概览)
- [核心特性](#核心特性)
- [快速开始](#快速开始)
- [配置参考](#配置参考)
- [智能体系统](#智能体系统)
- [工具系统](#工具系统)
- [技能系统（Skills）](#技能系统skills)
- [记忆与梦境](#记忆与梦境)
- [心跳任务](#心跳任务)
- [自动压缩](#自动压缩)
- [多代理编排](#多代理编排)
- [AgentHook 扩展](#agenthook-扩展)
- [HTTP API](#http-api)
- [管理后台](#管理后台)
- [WebUI](#webui)
- [LLM 提供商](#llm-提供商)
- [MCP 服务器](#mcp-服务器)
- [权限系统](#权限系统)
- [工作区隔离](#工作区隔离)
- [开发指南](#开发指南)

---

## 架构概览

```
┌─────────────────────────────────────────────────────────┐
│                        agentweb                         │
│          React 18 + TypeScript + Zustand WebUI          │
│          （含 Agents 面板：任务树 + 子代理状态实时展示）   │
└───────────────────────┬─────────────────────────────────┘
                        │ HTTP / SSE
┌───────────────────────▼─────────────────────────────────┐
│                    HTTP API (aiohttp)                    │
│   /v1/chat/completions  /v1/me  /v1/sessions  /v1/admin │
│   /v1/sessions/{id}/orchestrator/events  (SSE)          │
└───────────────────────┬─────────────────────────────────┘
                        │
┌───────────────────────▼─────────────────────────────────┐
│                   SessionRunner                         │
│  ┌─────────────────────────────────────────────────┐   │
│  │              AgentRunner (ReAct Loop)            │   │
│  │  think → tool_call → observe → think → ...      │   │
│  └──────────┬──────────────────────┬───────────────┘   │
│             │                      │                    │
│    ┌────────▼───────┐   ┌──────────▼──────────┐        │
│    │  LLM Provider  │   │    Tool Registry     │        │
│    │ Anthropic/OAI  │   │ shell/fs/web/mcp/... │        │
│    │ Azure/Bedrock  │   │ + orchestrate 工具   │        │
│    └────────────────┘   └──────────┬──────────-┘        │
└─────────────────────────────────────┼───────────────────┘
                                      │ orchestrate 工具调用
┌─────────────────────────────────────▼───────────────────┐
│                    Orchestrator                         │
│  任务树（DAG）+ 调度 + current_understanding            │
│  冲突仲裁 + human_gate + EventBus 实时推送              │
└──────────────┬──────────────────────────────────────────┘
               │ 派发（最小上下文 + 子代理工具集）
    ┌──────────┼──────────┐
    ▼          ▼          ▼
[Agent-A]  [Agent-B]  [Agent-C]   ← 无状态 Worker（SubagentManager）
```

**两种运行模式：**

- **HTTP 模式**：aiohttp 服务器，OpenAI 兼容 API，适合直接对接 WebUI 或第三方客户端
- **Redis 模式**：消费 Redis Streams 消息总线，适合多 worker 水平扩展

---

## 核心特性

| 特性 | 说明 |
|------|------|
| **ReAct 循环** | think → tool_call → observe，最多 10 次迭代，支持 ask_user 中断 |
| **流式输出** | SSE 实时 token 流 + 工具调用事件，OpenAI chunk 格式 |
| **多 LLM 提供商** | Anthropic、OpenAI、Azure OpenAI、AWS Bedrock、任意 OpenAI 兼容端点 |
| **工具系统** | 内置 shell、文件系统、Web 搜索/抓取、MCP、定时任务等 |
| **技能系统** | Markdown 文件驱动，支持 always-on 注入和按需引用 |
| **长期记忆** | MEMORY.md 持久化，Dream 后台巩固 |
| **心跳任务** | HEARTBEAT.md 驱动的定时主动执行 |
| **自动压缩** | 超过阈值自动 LLM 摘要压缩历史消息 |
| **多代理编排** | `orchestrate` 工具触发 Orchestrator，DAG 任务树 + 并发调度 + 冲突仲裁 + 实时可视化 |
| **AgentHook** | 插件扩展点，覆盖迭代生命周期 |
| **权限系统** | 用户级工具/技能 allow/deny 覆盖 |
| **工作区隔离** | 每用户独立工作区，shell/文件工具限制在工作区内 |
| **管理后台** | WebUI 内置用户管理、权限配置 |

---

## 快速开始

### 环境要求

- Python ≥ 3.11
- Node.js ≥ 18（仅 WebUI）
- Redis（可选，Redis 模式必须）

### 安装后端

```bash
cd agentcore
pip install -e .
```

### 配置

复制示例配置并编辑：

```bash
cp config.example.json config.json
```

最小配置（Anthropic）：

```json
{
  "default_provider": "anthropic",
  "providers": {
    "anthropic": {
      "api_key": "sk-ant-..."
    }
  }
}
```

### 启动服务

```bash
# HTTP 模式（默认监听 127.0.0.1:8900）
sagentclaw serve --config config.json

# 指定监听地址
sagentclaw serve --config config.json --host 0.0.0.0 --port 8900
```

### 启动 WebUI

```bash
cd agentweb
npm install
npm run dev        # 开发模式
npm run build      # 生产构建
```

---

## 配置参考

所有配置项均可通过 JSON 文件或环境变量（`SAGENTCLAW_` 前缀）设置。

### LLM 提供商

```json
{
  "default_provider": "anthropic",
  "default_model": "claude-sonnet-4-5",
  "providers": {
    "anthropic": {
      "api_key": "sk-ant-..."
    },
    "openai": {
      "api_key": "sk-...",
      "api_base": "https://api.openai.com/v1"
    },
    "azure": {
      "api_key": "...",
      "api_base": "https://xxx.openai.azure.com/"
    },
    "bedrock": {
      "region": "us-east-1",
      "profile": "default"
    },
    "custom": {
      "api_key": "...",
      "api_base": "https://your-endpoint/v1"
    }
  }
}
```

### 工作区与数据库

```json
{
  "workspace_root": "~/.sagentclaw/workspaces",
  "users_db_path": "~/.sagentclaw/_users/registry.db",
  "auto_register_enabled": true
}
```

### HTTP API

```json
{
  "api": {
    "enabled": true,
    "host": "127.0.0.1",
    "port": 8900,
    "timeout": 1200.0
  }
}
```

### 梦境（Dream）

```json
{
  "dream_enabled": true,
  "dream_interval_s": 600,
  "dream_startup_delay_s": 30,
  "dream_min_unprocessed": 5,
  "dream_max_events_per_run": 200
}
```

### 自动压缩（AutoCompact）

```json
{
  "autocompact_enabled": true,
  "autocompact_max_messages": 100,
  "autocompact_recent_messages": 8,
  "autocompact_interval_s": 300
}
```

### 心跳（Heartbeat）

```json
{
  "heartbeat_enabled": true,
  "heartbeat_interval_s": 1800,
  "heartbeat_timezone": "Asia/Shanghai"
}
```

### Shell 工具

```json
{
  "exec_tool": {
    "enable": true,
    "timeout": 60,
    "sandbox": "",
    "allow_patterns": [],
    "deny_patterns": []
  }
}
```

### Web 工具

```json
{
  "web_tools": {
    "enable": true,
    "proxy": null,
    "search": {
      "provider": "bing",
      "api_key": "...",
      "max_results": 10
    }
  }
}
```

### 安全

```json
{
  "restrict_to_workspace": true
}
```

---

## 智能体系统

### ReAct 循环

`AgentRunner` 执行标准 ReAct 循环，每轮最多 `max_iterations`（默认 10）次迭代：

```
用户消息
    │
    ▼
[迭代 1..N]
    │
    ├─ LLM 推理（流式或非流式）
    │
    ├─ 有工具调用？
    │   ├─ 是 → 执行工具 → 追加 tool_result → 继续迭代
    │   └─ ask_user → 暂停，等待用户回复
    │
    └─ 无工具调用 → 最终回复，结束
```

**检查点机制**：每次状态转换（awaiting_tools → tools_completed → final_response）后持久化，支持崩溃恢复。

### 上下文工程

系统提示按以下顺序组装：

1. **SOUL** — 智能体身份与指令（`{workspace}/SOUL.md`）
2. **USER** — 用户画像（`{workspace}/USER.md`）
3. **AGENTS** — 智能体行为指南（`{workspace}/AGENTS.md`）
4. **TOOLS** — 工具使用说明
5. **长期记忆** — `MEMORY.md` 内容
6. **Always Skills** — `always: true` 的技能直接注入
7. **Optional Skills** — 其余技能列表引用
8. **近期历史** — `history.jsonl` 最近 20 条，最多 16,000 字符

---

## 工具系统

### 内置工具

| 工具 | 说明 |
|------|------|
| `shell` | 执行 shell 命令，支持沙箱限制 |
| `read_file` / `write_file` / `edit_file` | 文件读写编辑 |
| `list_dir` | 目录列表 |
| `web_search` | Web 搜索（Bing 等） |
| `web_fetch` | 抓取网页内容 |
| `ask_user` | 向用户提问，中断循环等待回复 |
| `cron` | 创建/管理定时任务 |
| `spawn_subagent` | 启动子智能体 |
| `workspace_var` | 工作区变量读写 |
| `mcp_*` | MCP 服务器工具（动态注册） |

### 工具权限

每个工具可在用户级别设置 `allow` 或 `deny` 覆盖，默认全部允许。通过管理后台或 API 配置。

---

## 技能系统（Skills）

技能是 Markdown 文件驱动的可插拔能力模块。

### 目录结构

```
{workspace}/skills/
└── my-skill/
    └── SKILL.md        # 技能内容

agentcore/sagentclaw/skills/   # 内置技能（workspace 同名技能优先）
```

### SKILL.md 格式

```markdown
---
name: my-skill
description: 这个技能做什么
always: false           # true = 每次都注入系统提示
---

# 技能内容

具体的指令、知识或工具使用说明...
```

- `always: true`：每次对话都注入系统提示
- `always: false`（默认）：列在可用技能列表中，按需引用
- 同名技能：工作区技能覆盖内置技能

---

## 记忆与梦境

### 会话记忆

每次对话的消息追加写入 `{workspace}/sessions/{session_id}.json`，历史事件记录在 `history.jsonl`。

### 长期记忆

`{workspace}/MEMORY.md` 存储跨会话的持久知识，由 Dream 自动维护。

### 梦境（Dream）

Dream 是后台记忆巩固服务，定期将 `history.jsonl` 中的新事件提炼进 `MEMORY.md`：

```
history.jsonl (新事件)
        │
        ▼
   DreamConsolidator
        │  LLM 提炼
        ▼
   MEMORY.md (更新)
        │
        ▼
   .dream_cursor (推进)
```

- 仅在 `instance_id=0` 的 worker 上运行
- 默认每 600 秒扫描一次所有工作区
- 至少积累 5 条新事件才触发

---

## 心跳任务

在工作区创建 `HEARTBEAT.md` 文件，智能体会定期（默认每 30 分钟）主动执行其中描述的任务：

```markdown
# 心跳任务

## 每日早报
每天早上 9 点，搜索今日科技新闻并发送摘要。

## 监控告警
每小时检查服务器状态，异常时通知用户。
```

**两阶段执行：**
1. **决策阶段**：轻量 LLM 调用，判断当前是否需要执行
2. **执行阶段**：仅在需要时启动完整智能体轮次

---

## 自动压缩

当会话消息数超过 `autocompact_max_messages`（默认 100）时，自动触发压缩：

- 保留最近 `autocompact_recent_messages`（默认 8）条消息原文
- 用 LLM 将更早的消息摘要为一条系统消息
- 确保不截断工具调用/结果对（合法边界）
- 仅在 `instance_id=0` 的 worker 上运行

---

## 多代理编排

当任务需要多维度分析、多方案对比或并行调研时，主 agent 调用 `orchestrate` 工具，由 Orchestrator 统一管理所有子代理的调度、执行和结果聚合。

### 架构原则

- **Orchestrator 是唯一权威**：任务树的创建、调度、状态更新全部由 Orchestrator 负责
- **SubagentManager 是纯执行器**：只负责运行子代理，不感知任务树
- **子代理无递归**：子代理的工具集不含 `orchestrate`/`spawn`/`collect`，防止无限嵌套

### 使用方式

主 agent（LLM）调用 `orchestrate` 工具：

```
orchestrate(
  goal="从技术、成本、时间三个维度分析XX方案",
  subtasks='[
    {"instruction": "分析技术可行性"},
    {"instruction": "评估成本"},
    {"instruction": "评估时间周期，依赖技术分析结论", "depends_on": [0]}
  ]'
)
```

`orchestrate` 阻塞等待所有子任务完成，返回综合摘要。

### 实时可视化

WebUI 顶部的 **Agents** 按钮打开 Orchestrator 面板，实时展示任务树、子代理状态、冲突检测结果和最终摘要。事件通过 SSE 推送：`GET /v1/sessions/{id}/orchestrator/events`

### 编程接口

```python
# SessionRunner.orchestrate() 是底层入口（OrchestrateTool 内部调用）
final_state = await runner.orchestrate(
    envelope,
    goal="分析三个维度",
    subtasks=[
        {"instruction": "维度A"},
        {"instruction": "维度B"},
        {"instruction": "维度C"},
    ],
)
print(final_state.understanding.summary)
```

---

## AgentHook 扩展

通过继承 `AgentHook` 实现自定义插件，无需修改框架代码：

```python
from sagentclaw.agent.hook import AgentHook, AgentHookContext
from sagentclaw.agent.loop import AgentRunSpec

class MyHook(AgentHook):
    def wants_streaming(self) -> bool:
        return True  # 接收流式 delta

    async def before_iteration(self, ctx: AgentHookContext) -> None:
        print(f"迭代 {ctx.iteration} 开始，消息数: {len(ctx.messages)}")

    async def before_execute_tools(self, ctx: AgentHookContext) -> None:
        print(f"即将执行工具: {[tc['function']['name'] for tc in ctx.tool_calls]}")

    async def on_stream(self, ctx: AgentHookContext, delta: str) -> None:
        # 实时接收 token
        pass

    async def after_iteration(self, ctx: AgentHookContext) -> None:
        print(f"迭代结束，stop_reason={ctx.stop_reason}")

    def finalize_content(self, ctx: AgentHookContext, content: str | None) -> str:
        # 后处理最终回复内容
        return content or ""

# 注入到 AgentRunSpec
spec = AgentRunSpec(
    ...,
    hook=MyHook(),
)
```

**Hook 生命周期：**

```
before_iteration
    │
    ├─ [LLM 推理] → on_stream(delta) × N → on_stream_end
    │
    ├─ before_execute_tools
    │   └─ [工具执行]
    │
    └─ after_iteration
           │
           └─ finalize_content（仅最终回复）
```

---

## HTTP API

API 兼容 OpenAI 格式，可直接对接支持 OpenAI 的客户端。

### 认证

所有请求需携带：

```
Authorization: Bearer <user_id>
```

### 核心端点

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/health` | 健康检查 |
| `GET` | `/v1/me` | 当前用户信息（含工具、技能、is_admin） |
| `GET` | `/v1/models` | 可用模型列表 |
| `POST` | `/v1/chat/completions` | 对话（支持 `stream: true`） |
| `GET` | `/v1/sessions` | 会话列表 |
| `GET` | `/v1/sessions/{id}` | 会话详情 |
| `DELETE` | `/v1/sessions/{id}` | 删除会话 |

### 流式对话

```bash
curl -X POST http://localhost:8900/v1/chat/completions \
  -H "Authorization: Bearer myuser" \
  -H "Content-Type: application/json" \
  -d '{
    "stream": true,
    "session_id": "my-session-uuid",
    "messages": [{"role": "user", "content": "你好"}]
  }'
```

响应为 SSE 流，包含两种事件：

```
data: {"choices":[{"delta":{"content":"你好"}}]}

event: tool_call
data: {"phase":"calling","name":"web_search","call_id":"...","arguments":{}}

event: tool_call
data: {"phase":"completed","name":"web_search","call_id":"..."}
```

---

## 管理后台

WebUI 内置管理后台，需要 `is_admin=true` 的用户才能访问。

### 访问方式

登录后，在右上角个人下拉菜单中点击「管理后台」（仅管理员可见）。

### 功能

**用户管理：**
- 查看所有用户（支持按状态过滤）
- 创建用户
- 修改显示名、状态（启用/禁用）、管理员权限

**权限管理（用户详情侧边栏）：**
- 工具权限：为每个用户设置 `allow` / `deny` 覆盖，或重置为默认
- 技能权限：为每个用户启用/禁用特定技能

### 管理 API

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/v1/admin/users` | 列出所有用户（支持 `?status=` 过滤） |
| `POST` | `/v1/admin/users` | 创建用户 |
| `GET` | `/v1/admin/users/{id}` | 用户详情（含身份、会话、权限） |
| `PATCH` | `/v1/admin/users/{id}` | 更新 status / display_name / is_admin |
| `DELETE` | `/v1/admin/users/{id}` | 软禁用用户 |
| `GET/PUT/DELETE` | `/v1/admin/users/{id}/tools/{name}` | 工具权限 CRUD |
| `GET/PUT/DELETE` | `/v1/admin/users/{id}/skills/{name}` | 技能权限 CRUD |
| `GET` | `/v1/admin/tools` | 系统所有可用工具 |
| `GET` | `/v1/admin/skills` | 系统所有可用技能 |

---

## WebUI

基于 React 18 + TypeScript + Zustand 构建。

### 主要页面

| 路径 | 说明 |
|------|------|
| `/login` | AD 认证登录 |
| `/chat` | 主对话界面 |
| `/files` | 工作区文件管理器 |
| `/admin` | 管理后台（仅管理员） |

### 对话界面功能

- 多会话管理（创建、切换、删除）
- 模型选择器
- 流式消息渲染（Markdown + 代码高亮）
- 工具调用状态实时展示
- 深色/浅色主题切换

### 文件管理器

- 目录浏览、创建、重命名、删除
- 文件上传/下载
- 文本文件在线编辑（Ctrl+S 保存）
- 复制/移动操作

---

## LLM 提供商

### Anthropic

```json
{
  "providers": {
    "anthropic": {
      "api_key": "sk-ant-..."
    }
  }
}
```

支持 Claude 3.x / 4.x 系列，包括 extended thinking。

### OpenAI

```json
{
  "providers": {
    "openai": {
      "api_key": "sk-...",
      "api_base": "https://api.openai.com/v1"
    }
  }
}
```

### Azure OpenAI

```json
{
  "providers": {
    "azure": {
      "api_key": "...",
      "api_base": "https://your-resource.openai.azure.com/"
    }
  }
}
```

### AWS Bedrock

```json
{
  "providers": {
    "bedrock": {
      "region": "us-east-1",
      "profile": "default"
    }
  }
}
```

### 任意 OpenAI 兼容端点

```json
{
  "providers": {
    "local": {
      "api_key": "none",
      "api_base": "http://localhost:11434/v1"
    }
  }
}
```

---

## MCP 服务器

通过 MCP（Model Context Protocol）接入外部工具服务：

```json
{
  "mcp_servers": {
    "filesystem": {
      "type": "stdio",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]
    },
    "my-service": {
      "type": "sse",
      "url": "http://localhost:3000/sse"
    },
    "another": {
      "type": "streamableHttp",
      "url": "http://localhost:4000/mcp",
      "headers": {"Authorization": "Bearer token"}
    }
  }
}
```

MCP 工具自动注册到工具注册表，受权限系统管控。

---

## 权限系统

### 用户状态

- `active`：正常使用
- `disabled`：禁止访问所有 API

### 工具权限

默认所有工具对所有用户开放。可在用户级别覆盖：

```bash
# 通过 API 禁止某用户使用 shell 工具
PUT /v1/admin/users/{user_id}/tools/shell
{"effect": "deny"}

# 恢复默认
DELETE /v1/admin/users/{user_id}/tools/shell
```

### 技能权限

默认所有技能对所有用户启用。可在用户级别关闭：

```bash
PUT /v1/admin/users/{user_id}/skills/my-skill
{"enabled": false}
```

### 管理员

`is_admin=true` 的用户可访问 `/v1/admin/*` 端点和 WebUI 管理后台。

---

## 工作区隔离

每个用户拥有独立的工作区目录：

```
{workspace_root}/{channel}/{user_id}/workspace/
├── SOUL.md          # 智能体身份指令
├── USER.md          # 用户画像
├── AGENTS.md        # 智能体行为指南
├── MEMORY.md        # 长期记忆（Dream 自动维护）
├── HEARTBEAT.md     # 心跳任务定义（可选）
├── history.jsonl    # 历史事件日志
├── sessions/        # 会话文件
│   └── {session_id}.json
└── skills/          # 用户自定义技能
    └── my-skill/
        └── SKILL.md
```

开启 `restrict_to_workspace: true`（默认）后，shell 和文件系统工具被限制在工作区目录内，无法访问系统其他路径。

---

## 开发指南

### 运行测试

```bash
cd agentcore
pytest tests/ -v
```

### 代码检查

```bash
ruff check agentcore/
```

### 添加自定义工具

在 `agentcore/sagentclaw/agent/tools/` 下创建新文件，继承 `BaseTool`，然后在 `builtin.py` 中注册。

### 添加新 LLM 提供商

在 `agentcore/sagentclaw/providers/` 下实现 `LLMProvider` 接口，在 `factory.py` 中注册提供商名称。

### 添加自定义频道

在 `agentcore/sagentclaw/channels/` 下实现频道适配器，接入 Redis 消息总线。

### 项目规范

- 行长度：100 字符
- Linter：`ruff`（规则 E、F、I、N、W，忽略 E501）
- 测试：`pytest`，`asyncio_mode = "auto"`
- 核心路径（`agent/loop.py`、`agent/runner.py`）改动需最小化并充分说明
- 新能力优先通过 channels/、tools/、skills 或 MCP 扩展，不改核心

---

## License

MIT
