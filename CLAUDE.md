# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

sagentclaw is a lightweight, open-source AI agent framework written in Python with a React/TypeScript WebUI. It centers around a small agent loop that receives messages from chat channels, invokes an LLM provider, executes tools, and manages session memory.

Multi-agent orchestration is built in: the `orchestrate` tool lets the main agent decompose complex tasks into parallel subtasks managed by the Orchestrator. The Orchestrator is the single authority over the task tree; SubagentManager is a pure executor.

## Development Commands

```bash
# Run tests
cd agentcore && pytest tests/ -v

# Run a single test
pytest tests/test_orchestrate_tool.py::TestOrchestrateToolContract -v

# Lint
ruff check agentcore/

# Build and restart services
docker compose build --no-cache && docker compose up -d
```

## Project-Specific Notes

- Architecture constraints: [`.agent/design.md`](.agent/design.md)
- Security boundaries: [`.agent/security.md`](.agent/security.md)
- Common gotchas: [`.agent/gotchas.md`](.agent/gotchas.md)
- Multi-agent design: [`/data/workspace/liujinlong/service/loopdemo/muti-agent/architecture.md`](../loopdemo/muti-agent/architecture.md)

## Multi-Agent Architecture

```
用户消息 → SessionRunner.dispatch → 主 agent LLM
                                         │
                                    orchestrate 工具
                                         │
                                    Orchestrator（任务树 + 调度）
                                         │
                                    SubagentManager（纯执行器）
                                         │
                                    子代理（无状态 Worker）
```

Key rules:
- `orchestrate` is the **only** multi-agent entry point for the main agent
- `spawn`/`collect` are **not** registered in the main agent's tool registry
- Subagent tool registry excludes `orchestrate`/`spawn`/`collect` (no recursion)
- `task_tree_updated` events are emitted exclusively by the Orchestrator
- `SubagentManager` is injected via `RunnerDeps.subagent_manager` (shared instance)

## Code Style

- Line length: 100.
- Linting: `ruff` with rules E, F, I, N, W (E501 ignored).
- pytest with `asyncio_mode = "auto"`.
- Tests live in `agentcore/tests/`. New features need tests.
