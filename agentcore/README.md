# SAgentClaw

A personal AI agent framework with workspace isolation, multi-agent orchestration, and Redis Streams message bus.

## Highlights

- **Per-user workspace isolation**: every `{channel}/{user_id}` gets its own workspace containing memory, sessions, skills, and configuration files. Tool execution is confined to the workspace by default.
- **Multi-agent orchestration**: the `orchestrate` tool lets the main agent decompose complex tasks into parallel subtasks. The Orchestrator owns the DAG task tree, schedules subagents, arbitrates conflicts, and streams real-time events to the frontend via SSE.
- **Redis Streams MessageBus**: durable, replayable, recoverable across restarts. Supports multi-instance deployments with session-key-based sharding.
- **ReAct + AgentLoop**: structured tool-calling with thinking blocks; no string parsing.
- **Pluggable memory**: dual-layer (`MEMORY.md` + `history.jsonl`) today, with reserved hooks for semantic recall via sqlite-vec.

## Quick Start

```bash
# install (dev)
pip install -e '.[dev]'

# sanity-check environment
python -m sagentclaw doctor

# run the worker
python -m sagentclaw
```

## Layout

```
sagentclaw/
├── agent/
│   ├── loop.py          # AgentRunner (ReAct loop)
│   ├── runner.py        # SessionRunner + orchestrate()
│   ├── subagent.py      # SubagentManager (pure executor)
│   ├── orchestrator/    # Orchestrator, TaskTree, Scheduler, Arbiter, EventBus
│   └── tools/
│       ├── orchestrate.py  # OrchestrateTool — main agent's multi-agent entry point
│       └── ...
├── bus/          # Redis Streams MessageBus
├── channels/     # Channel adapters (Web, WebSocket, DingTalk, ...)
├── providers/    # LLM providers (Anthropic, OpenAI, Bedrock, ...)
├── session/      # Session manager (per-workspace)
├── workspace/    # WorkspaceResolver + session-key utilities
├── security/     # Path whitelist & sandbox checks
├── config/       # pydantic-settings based configuration
├── cli/          # typer CLI entry
├── utils/        # Logging, errors, helpers
├── templates/    # SOUL/USER/AGENTS/HEARTBEAT/TOOLS.md templates
└── skills/       # Bundled skill definitions
```

## Multi-Agent Architecture

```
主 agent LLM
    │ orchestrate 工具
    ▼
Orchestrator (task tree + scheduling + understanding)
    │ spawn_request
    ▼
SubagentManager → 子代理 × N (无状态 Worker)
    │
    ▼
EventBus → SSE → 前端 Agents 面板
```

Key invariants:
- `orchestrate` is the only multi-agent entry point for the main agent
- `spawn`/`collect` are not in the main agent's tool registry
- Subagent tool registry excludes `orchestrate`/`spawn`/`collect`
- `task_tree_updated` events come exclusively from the Orchestrator

## Status

Production-ready core. See `docs/` for API and SDK documentation.
