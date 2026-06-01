"""SAgentClaw SDK — high-level programmatic interface.

Lets external projects embed a fully-featured agent without wiring up
the HTTP server or Redis bus.  The SDK handles config loading, provider
creation, tool registration, workspace isolation, and session memory.

Typical usage::

    from sagentclaw.sdk import SAgent

    agent = SAgent.from_config("config.json")
    result = await agent.run("今天苏州天气如何？")
    print(result.content)

Multi-turn conversation (session persisted across calls)::

    agent = SAgent.from_config("config.json")
    r1 = await agent.run("我叫 Alice", session_key="chat:alice:main")
    r2 = await agent.run("我叫什么名字？", session_key="chat:alice:main")
    # r2.content will reference Alice

Custom agent with extra tools and a hook::

    from sagentclaw.sdk import SAgent, RunResult
    from sagentclaw.agent.hook import AgentHook, AgentHookContext
    from sagentclaw.agent.tools.base import Tool, tool_parameters
    from sagentclaw.agent.tools.schema import StringSchema, tool_parameters_schema

    @tool_parameters(tool_parameters_schema(
        name=StringSchema("Name to greet"),
        required=["name"],
    ))
    class GreetTool(Tool):
        @property
        def name(self) -> str: return "greet"
        @property
        def description(self) -> str: return "Greet someone by name"
        async def execute(self, name: str, **_) -> str:
            return f"Hello, {name}!"

    class LogHook(AgentHook):
        async def after_iteration(self, ctx: AgentHookContext) -> None:
            print(f"iteration {ctx.iteration} done, stop={ctx.stop_reason}")

    agent = (
        SAgent.from_config("config.json")
        .with_tool(GreetTool())
        .with_workspace("/tmp/my_workspace")
    )
    result = await agent.run("Greet Alice", hooks=[LogHook()])
    print(result.content)

Multi-agent orchestration (via gateway / HTTP path):

    The ``orchestrate`` tool is registered in the main agent's tool registry
    when running through the gateway (``sagentclaw gateway``).  The LLM calls
    it to decompose complex tasks into parallel subtasks managed by the
    Orchestrator.  The SDK's ``SAgent`` does not expose ``orchestrate``
    directly — use ``SessionRunner.orchestrate()`` for programmatic access::

        final_state = await runner.orchestrate(
            envelope,
            goal="从三个维度分析方案",
            subtasks=[
                {"instruction": "分析技术可行性"},
                {"instruction": "评估成本"},
                {"instruction": "评估时间周期", "depends_on": [0]},
            ],
        )
        print(final_state.understanding.summary)

    See ``docs/SDK.md`` § 多代理编排 for the full wiring example.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sagentclaw.agent.hook import AgentHook, AgentHookContext
from sagentclaw.agent.loop import AgentRunner, AgentRunSpec
from sagentclaw.agent.orchestrator.event_bus import EventBus, OrchestratorEvent
from sagentclaw.agent.orchestrator.human_gate import (
    HumanGateManager,
    HumanGateRequest,
    HumanGateResponse,
)
from sagentclaw.agent.skills import SkillsLoader, builtin_skills_dir
from sagentclaw.agent.tools import PermissionAwareRegistry, ToolContext, default_tool_registry
from sagentclaw.agent.tools.base import Tool
from sagentclaw.providers.base import LLMProvider

# Re-export for callers who import from sdk
__all__ = [
    "SAgent",
    "RunResult",
    "OrchestratorResult",
    "AgentHook",
    "AgentHookContext",
    "HumanGateRequest",
    "HumanGateResponse",
    "OrchestratorEvent",
]

# Type alias for human gate handler
HumanGateHandler = Callable[[HumanGateRequest], Coroutine[Any, Any, HumanGateResponse]]

# ---------------------------------------------------------------------------
# Public result type
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class RunResult:
    """Result of a single agent run."""

    content: str
    stop_reason: str
    tools_used: list[str]
    messages: list[dict[str, Any]]


@dataclass
class OrchestratorResult:
    """Result of a multi-agent orchestration run."""

    goal: str
    summary: str                        # LLM-generated synthesis
    facts: list[dict[str, Any]]         # confirmed findings
    hypotheses: list[dict[str, Any]]    # unverified findings
    conflicts: list[dict[str, Any]]     # unresolved conflicts
    task_count: int

    @classmethod
    def _from_state(cls, state: Any) -> "OrchestratorResult":
        u = state.understanding
        return cls(
            goal=state.goal,
            summary=u.summary or "",
            facts=[{"content": f.content, "source": f.source, "confidence": f.confidence}
                   for f in u.facts],
            hypotheses=[{"content": h.content, "source": h.source, "confidence": h.confidence}
                        for h in u.hypotheses],
            conflicts=[{"topic": c.topic, "positions": dict(c.positions)}
                       for c in u.conflicts],
            task_count=0,  # filled by caller
        )


# ---------------------------------------------------------------------------
# Internal capture hook
# ---------------------------------------------------------------------------

class _CaptureHook(AgentHook):
    """Collects tool usage and final content for RunResult."""

    def __init__(self) -> None:
        self.tools_used: list[str] = []
        self.messages: list[dict[str, Any]] = []

    async def after_iteration(self, ctx: AgentHookContext) -> None:
        for tc in ctx.tool_calls or []:
            name = tc.get("function", {}).get("name") or tc.get("name", "")
            if name:
                self.tools_used.append(name)
        self.messages = list(ctx.messages)


# ---------------------------------------------------------------------------
# SDK facade
# ---------------------------------------------------------------------------

class SAgent:
    """Programmatic facade for running a SAgentClaw agent.

    Instances are immutable-ish: ``with_*`` methods return a new instance
    so the original is unaffected.

    Args:
        provider:   LLM provider (Anthropic, OpenAI-compat, Bedrock, …).
        model:      Model ID to use.  Falls back to provider default.
        workspace:  Workspace directory for this agent.  Defaults to a
                    temporary directory under ``~/.sagentclaw/sdk``.
        registry:   Tool registry.  Defaults to ``default_tool_registry()``.
        skills:     SkillsLoader.  Defaults to builtin skills only.
        max_iterations: Maximum ReAct loop iterations per run (default 10).
        user_id:    User identity for permission checks (default ``"sdk"``).
        restrict_to_workspace: Confine shell/fs tools to workspace (default True).
        session_factory: Optional SQLAlchemy sessionmaker.  When supplied,
                    sessions are persisted via SessionRunner so multi-turn
                    history survives across ``run()`` calls and users are
                    auto-registered on first use.
    """

    def __init__(
        self,
        provider: LLMProvider,
        *,
        model: str = "",
        workspace: Path | None = None,
        registry: PermissionAwareRegistry | None = None,
        skills: SkillsLoader | None = None,
        max_iterations: int = 10,
        max_tool_result_chars: int = 16_000,
        context_max_recent_history: int = 20,
        context_max_history_chars: int = 16_000,
        concurrent_tools: bool = True,
        user_id: str = "sdk",
        restrict_to_workspace: bool = True,
        session_factory: Any | None = None,
        # Multi-agent
        enable_orchestration: bool = True,
        human_gate_handler: HumanGateHandler | None = None,
        # Context section permissions: dict of section → bool
        # Sections: soul, user_profile, agent_instructions, tools_guide,
        #           long_term_memory, skills, recent_history
        context_sections: dict[str, bool] | None = None,
    ) -> None:
        self._provider = provider
        self._model = model or provider.get_default_model()
        self._workspace = workspace or (
            Path.home() / ".sagentclaw" / "sdk" / "default"
        )
        self._registry = registry or default_tool_registry()
        self._skills = skills or SkillsLoader(
            workspace=self._workspace,
            builtin_dir=builtin_skills_dir(),
        )
        self._max_iterations = max_iterations
        self._max_tool_result_chars = max_tool_result_chars
        self._context_max_recent_history = context_max_recent_history
        self._context_max_history_chars = context_max_history_chars
        self._concurrent_tools = concurrent_tools
        self._user_id = user_id
        self._restrict_to_workspace = restrict_to_workspace
        self._session_factory = session_factory
        self._enable_orchestration = enable_orchestration
        self._human_gate_handler = human_gate_handler
        self._context_sections = context_sections or {}
        self._runner = AgentRunner(provider)
        # Lazily created when first needed
        self._event_bus: EventBus | None = None
        self._human_gate_manager: HumanGateManager | None = None

    # ------------------------------------------------------------------ factories

    @classmethod
    def from_config(
        cls,
        config_path: str | Path | None = None,
        *,
        workspace: str | Path | None = None,
        user_id: str = "sdk",
    ) -> SAgent:
        """Create an SAgent from a ``config.json`` file.

        Args:
            config_path: Path to config file.  Defaults to
                ``~/.sagentclaw/config.json``.
            workspace:   Override workspace directory.
            user_id:     User identity for permission checks.
        """
        from sagentclaw.config.loader import load_settings
        from sagentclaw.providers.factory import load_provider

        resolved: Path | None = None
        if config_path is not None:
            resolved = Path(config_path).expanduser().resolve()
            if not resolved.exists():
                raise FileNotFoundError(f"Config not found: {resolved}")

        settings = load_settings(resolved)
        from sagentclaw.utils.logging import configure_logging
        configure_logging(level=settings.log_level, log_file=settings.log_file, enabled=settings.logger)
        provider = load_provider(settings)

        ws: Path
        if workspace is not None:
            ws = Path(workspace).expanduser().resolve()
        else:
            ws = settings.workspace_root / "sdk" / user_id / "workspace"
        ws.mkdir(parents=True, exist_ok=True)

        # Build tool registry with exec_tool config applied
        registry = default_tool_registry()
        ec = settings.exec_tool
        if ec.enable:
            from sagentclaw.agent.tools.shell import ExecTool
            registry.unregister("exec")
            registry.register(ExecTool(
                timeout=ec.timeout,
                sandbox=ec.sandbox,
                path_append=ec.path_append,
                allow_patterns=list(ec.allow_patterns),
                deny_patterns=list(ec.deny_patterns),
                allowed_env_keys=list(ec.allowed_env_keys),
                restrict_to_workspace=settings.restrict_to_workspace,
            ))
        else:
            registry.unregister("exec")

        # Wire MCP servers if configured
        if settings.mcp_servers:
            try:
                from sagentclaw.agent.tools.mcp import connect_mcp_servers
                connect_mcp_servers(registry, settings.mcp_servers)
            except Exception:
                pass

        skills = SkillsLoader(
            workspace=ws,
            builtin_dir=builtin_skills_dir(),
        )

        # Build session_factory for persistence support
        from sagentclaw.users.db import create_users_engine, make_session_factory
        engine = create_users_engine(settings.users_db_path)
        session_factory = make_session_factory(engine)

        return cls(
            provider,
            model=settings.default_model or "",
            workspace=ws,
            registry=registry,
            skills=skills,
            max_iterations=settings.max_iterations,
            max_tool_result_chars=settings.max_tool_result_chars,
            context_max_recent_history=settings.context_max_recent_history,
            context_max_history_chars=settings.context_max_history_chars,
            concurrent_tools=settings.concurrent_tools,
            user_id=user_id,
            restrict_to_workspace=settings.restrict_to_workspace,
            session_factory=session_factory,
        )

    @classmethod
    def from_provider(
        cls,
        provider: LLMProvider,
        *,
        model: str = "",
        workspace: str | Path | None = None,
        user_id: str = "sdk",
        session_factory: Any | None = None,
    ) -> SAgent:
        """Create an SAgent directly from a provider instance.

        Useful when you want full control over the provider without a
        config file::

            from sagentclaw.providers.openai_compat_provider import OpenAICompatProvider
            provider = OpenAICompatProvider(api_key="sk-...", default_model="gpt-4o")
            agent = SAgent.from_provider(provider)
        """
        ws: Path | None = None
        if workspace is not None:
            ws = Path(workspace).expanduser().resolve()
            ws.mkdir(parents=True, exist_ok=True)
        return cls(provider, model=model, workspace=ws, user_id=user_id,
                   session_factory=session_factory)

    # ------------------------------------------------------------------ builder methods

    def with_tool(self, tool: Tool) -> SAgent:
        """Return a new SAgent with *tool* added to the registry."""
        new = self._copy()
        new._registry.register(tool)
        return new

    def with_workspace(self, workspace: str | Path) -> SAgent:
        """Return a new SAgent using *workspace* as the working directory."""
        ws = Path(workspace).expanduser().resolve()
        ws.mkdir(parents=True, exist_ok=True)
        new = self._copy()
        new._workspace = ws
        new._skills = SkillsLoader(workspace=ws, builtin_dir=builtin_skills_dir())
        return new

    def with_model(self, model: str) -> SAgent:
        """Return a new SAgent using *model*."""
        new = self._copy()
        new._model = model
        return new

    def with_max_iterations(self, n: int) -> SAgent:
        """Return a new SAgent with a different iteration cap."""
        new = self._copy()
        new._max_iterations = n
        return new

    def with_user(self, user_id: str) -> SAgent:
        """Return a new SAgent scoped to *user_id*."""
        new = self._copy()
        new._user_id = user_id
        return new

    def with_session_factory(self, session_factory: Any) -> SAgent:
        """Return a new SAgent with session persistence enabled."""
        new = self._copy()
        new._session_factory = session_factory
        return new

    def with_orchestration(self, enabled: bool = True) -> SAgent:
        """Enable or disable the orchestrate tool for the main agent.

        When enabled (default), the LLM can call ``orchestrate`` to decompose
        complex tasks into parallel subtasks managed by the Orchestrator.
        """
        new = self._copy()
        new._enable_orchestration = enabled
        return new

    def with_human_gate_handler(self, handler: HumanGateHandler) -> SAgent:
        """Register a handler called when the Orchestrator needs human approval.

        The handler receives a :class:`HumanGateRequest` and must return a
        :class:`HumanGateResponse`::

            async def my_handler(req: HumanGateRequest) -> HumanGateResponse:
                print(f"Gate: {req.reason}")
                answer = input("approve? [y/n] ")
                resolution = "approved" if answer == "y" else "rejected"
                return HumanGateResponse(gate_id=req.gate_id, resolution=resolution)

            agent = agent.with_human_gate_handler(my_handler)
        """
        new = self._copy()
        new._human_gate_handler = handler
        return new

    def with_context_sections(self, **sections: bool) -> SAgent:
        """Control which system-prompt sections are visible to the LLM.

        Available sections: ``soul``, ``user_profile``, ``agent_instructions``,
        ``tools_guide``, ``long_term_memory``, ``skills``, ``recent_history``.

        Example — disable memory and heartbeat context::

            agent = agent.with_context_sections(long_term_memory=False, soul=True)
        """
        new = self._copy()
        new._context_sections = {**self._context_sections, **sections}
        return new

    # ------------------------------------------------------------------ run

    async def run(
        self,
        message: str,
        *,
        session_key: str | None = None,
        system_prompt: str | None = None,
        hooks: list[AgentHook] | None = None,
        context_messages: list[dict[str, Any]] | None = None,
    ) -> RunResult:
        """Run the agent on *message* and return the result.

        Args:
            message:          User message to process.
            session_key:      Session identifier.  A random UUID is used if
                              omitted (stateless single-turn mode).  Pass the
                              same key across calls for multi-turn history when
                              session_factory is configured.
            system_prompt:    Override the system prompt built from workspace
                              files (SOUL.md, MEMORY.md, etc.).
            hooks:            Lifecycle hooks for this run only.
            context_messages: Prepend these messages before the user message
                              (e.g. prior conversation history).  Ignored when
                              session_factory is set (history comes from the
                              persisted session instead).
        """
        return await self._run_stateless(
            message,
            session_key=session_key,
            system_prompt=system_prompt,
            hooks=hooks,
            context_messages=context_messages,
        )

    async def run_stream(
        self,
        message: str,
        *,
        session_key: str | None = None,
        system_prompt: str | None = None,
        hooks: list[AgentHook] | None = None,
        on_chunk: Any = None,
        on_tool: Any = None,
        context_messages: list[dict[str, Any]] | None = None,
    ) -> RunResult:
        """Run the agent with streaming token output.

        Args:
            message:      User message.
            session_key:  Session identifier.
            system_prompt: Override system prompt.
            hooks:        Lifecycle hooks for this run only.
            on_chunk:     ``async def(delta: str)`` called for each token.
            on_tool:      ``async def(event: dict)`` called for tool events.
            context_messages: Prior conversation history.
        """
        return await self._run_stateless(
            message,
            session_key=session_key,
            system_prompt=system_prompt,
            hooks=hooks,
            context_messages=context_messages,
            progress_callback=on_chunk,
            tool_event_callback=on_tool,
        )

    async def _run_stateless(
        self,
        message: str,
        *,
        session_key: str | None = None,
        system_prompt: str | None = None,
        hooks: list[AgentHook] | None = None,
        context_messages: list[dict[str, Any]] | None = None,
        progress_callback: Any | None = None,
        tool_event_callback: Any | None = None,
    ) -> RunResult:
        """Unified stateless run path for both run() and run_stream()."""
        self._workspace.mkdir(parents=True, exist_ok=True)
        sk = session_key or f"sdk:{self._user_id}:{uuid.uuid4().hex[:8]}"

        # Session persistence path — delegate to SessionRunner
        if self._session_factory is not None:
            return await self._run_with_session(
                sk, message,
                system_prompt=system_prompt,
                hooks=hooks,
                progress_callback=progress_callback,
                tool_event_callback=tool_event_callback,
            )

        # Stateless path (no persistence).
        messages = await self._build_messages(
            message, system_prompt=system_prompt,
            context_messages=context_messages, session_key=sk,
        )

        tool_ctx = ToolContext(
            workspace=self._workspace,
            user_id=self._user_id,
            session_key=sk,
            restrict_to_workspace=self._restrict_to_workspace,
        )

        capture = _CaptureHook()
        combined_hooks = [capture, *(hooks or [])]
        composite = _CompositeHook(combined_hooks)

        spec = AgentRunSpec(
            initial_messages=messages,
            tools=self._registry,
            tool_context=tool_ctx,
            model=self._model,
            max_iterations=self._max_iterations,
            max_tool_result_chars=self._max_tool_result_chars,
            concurrent_tools=self._concurrent_tools,
            hook=composite,
            progress_callback=progress_callback,
            tool_event_callback=tool_event_callback,
        )

        result = await self._runner.run(spec)
        return RunResult(
            content=result.final_content or "",
            stop_reason=result.stop_reason,
            tools_used=result.tools_used,
            messages=result.messages,
        )

    # ------------------------------------------------------------------ multi-agent

    async def orchestrate(
        self,
        goal: str,
        subtasks: list[dict[str, Any]],
        *,
        session_key: str | None = None,
        max_concurrent: int = 10,
        on_event: Callable[[OrchestratorEvent], Any] | None = None,
    ) -> OrchestratorResult:
        """Run a multi-agent orchestration directly (without LLM deciding).

        Args:
            goal:           High-level objective passed to every subagent.
            subtasks:       List of subtask dicts.  Each must have
                            ``instruction`` (str).  Optional keys:
                            ``depends_on`` (list[int], 0-based indices),
                            ``priority`` (int), ``estimated_cost`` (int).
            session_key:    Session to persist state in.  Random key if omitted.
            max_concurrent: Maximum parallel subagents (default 10).
            on_event:       Optional async or sync callback for real-time
                            orchestrator events (task_tree_updated,
                            subagent_status, orchestrator_completed, …).

        Returns:
            :class:`OrchestratorResult` with summary, facts, hypotheses,
            conflicts.

        Example::

            result = await agent.orchestrate(
                goal="从三个维度分析方案",
                subtasks=[
                    {"instruction": "分析技术可行性"},
                    {"instruction": "评估成本"},
                    {"instruction": "评估时间周期", "depends_on": [0]},
                ],
                on_event=lambda e: print(e.type, e.data.get("status", "")),
            )
            print(result.summary)
        """
        if self._session_factory is None:
            raise RuntimeError(
                "orchestrate() requires session_factory. "
                "Use SAgent.from_config() or .with_session_factory()."
            )

        from sagentclaw.bus.envelope import Envelope
        from sagentclaw.users.registry import UserRegistry

        sk = session_key or f"sdk:{self._user_id}:{uuid.uuid4().hex[:8]}"
        self._workspace.mkdir(parents=True, exist_ok=True)

        user_registry = UserRegistry(self._session_factory)
        user_registry.get_or_create(self._user_id)

        event_bus, session_runner = self._build_subagent_infrastructure()
        human_gate_manager = self._get_human_gate_manager()

        # Wire human gate handler — create a cancellable task
        gate_loop_task: asyncio.Task[None] | None = None
        if human_gate_manager is not None and self._human_gate_handler is not None:
            gate_loop_task = asyncio.create_task(
                self._run_human_gate_loop(human_gate_manager),
                name="sdk-human-gate-loop",
            )

        # Subscribe to events before starting so we don't miss any
        queue: asyncio.Queue[OrchestratorEvent] | None = None
        event_task: asyncio.Task[None] | None = None
        if on_event is not None:
            queue = await event_bus.subscribe(sk.rsplit(":", 1)[-1])
            event_task = asyncio.create_task(
                self._forward_events(queue, on_event),
                name="sdk-event-forwarder",
            )

        envelope = Envelope(
            session_key=sk,
            channel="sdk",
            user_id=self._user_id,
            payload={"text": goal},
        )

        try:
            final_state = await session_runner.orchestrate(
                envelope,
                goal=goal,
                subtasks=subtasks,
                max_concurrent=max_concurrent,
            )
        finally:
            if gate_loop_task is not None:
                gate_loop_task.cancel()
                try:
                    await gate_loop_task
                except asyncio.CancelledError:
                    pass
            # Drain remaining events before cancelling the forwarder so the
            # caller's on_event callback receives orchestrator_completed.
            if event_task is not None and queue is not None:
                await asyncio.sleep(0)  # yield to let event_task process queued events
                event_task.cancel()
                try:
                    await event_task
                except asyncio.CancelledError:
                    pass
                await event_bus.unsubscribe(sk.rsplit(":", 1)[-1], queue)

        result = OrchestratorResult._from_state(final_state)
        result.task_count = len(subtasks)
        return result

    async def orchestrator_events(
        self,
        session_key: str,
    ) -> AsyncIterator[OrchestratorEvent]:
        """Async generator that yields real-time orchestrator events.

        Yields events until the orchestration completes
        (``orchestrator_completed`` event) or the generator is closed.

        Usage::

            async for event in agent.orchestrator_events("sdk:alice:sess"):
                if event.type == "task_tree_updated":
                    nodes = event.data["nodes"]
                    print(f"{sum(n['status']=='done' for n in nodes)}/{len(nodes)} done")
                elif event.type == "orchestrator_completed":
                    print("Summary:", event.data["summary"])
                    break
        """
        event_bus = self._get_event_bus()
        session_id = session_key.rsplit(":", 1)[-1]
        queue = await event_bus.subscribe(session_id)
        try:
            while True:
                event = await queue.get()
                yield event
                if event.type == "orchestrator_completed":
                    break
        finally:
            await event_bus.unsubscribe(session_id, queue)

    # ------------------------------------------------------------------ private

    def _build_runner_deps(
        self,
        workspace_resolver: Any,
        event_bus: EventBus,
        subagent_manager: Any,
    ) -> Any:
        """Build RunnerDeps and return a SessionRunner."""
        from sagentclaw.agent.runner import RunnerDeps, SessionRunner

        runner_deps = RunnerDeps(
            provider=self._provider,
            model=self._model,
            tool_registry=self._registry,
            workspace_resolver=workspace_resolver,
            session_factory=self._session_factory,
            restrict_to_workspace=self._restrict_to_workspace,
            skills=self._skills,
            event_bus=event_bus,
            subagent_manager=subagent_manager,
        )
        return SessionRunner(runner_deps)

    def _build_subagent_infrastructure(self):
        """Create shared subagent infrastructure (EventBus, SubagentManager, SessionRunner)."""
        from sagentclaw.agent.subagent import SubagentManager
        from sagentclaw.workspace.resolver import WorkspaceResolver

        event_bus = self._get_event_bus()
        workspace_resolver = WorkspaceResolver(self._workspace.parent)

        subagent_registry = self._registry.copy()
        for _n in ("orchestrate", "spawn", "collect"):
            subagent_registry.unregister(_n)

        subagent_manager = SubagentManager(
            self._provider, model=self._model,
            tool_registry=subagent_registry, event_bus=event_bus,
        )

        session_runner = self._build_runner_deps(workspace_resolver, event_bus, subagent_manager)
        return event_bus, session_runner

    async def _run_with_session(
        self,
        session_key: str,
        message: str,
        *,
        system_prompt: str | None = None,
        hooks: list[AgentHook] | None = None,
        progress_callback: Any | None = None,
        tool_event_callback: Any | None = None,
    ) -> RunResult:
        """Persistent path: delegates to SessionRunner for history + user registration."""
        from sagentclaw.agent.tools.orchestrate import OrchestrateTool
        from sagentclaw.bus.envelope import Envelope
        from sagentclaw.users.registry import UserRegistry

        user_registry = UserRegistry(self._session_factory)
        user_registry.get_or_create(self._user_id)

        event_bus, session_runner = self._build_subagent_infrastructure()
        human_gate_manager = self._get_human_gate_manager()

        # Register OrchestrateTool into main registry if orchestration enabled
        if self._enable_orchestration and self._registry.get("orchestrate") is None:
            self._registry.register(OrchestrateTool(session_runner))

        # Wire human gate handler — fire-and-forget is intentional here since
        # dispatch() is a single-turn call; the gate loop is cancelled when the
        # event loop exits the test or the process ends.
        if human_gate_manager is not None and self._human_gate_handler is not None:
            asyncio.ensure_future(self._run_human_gate_loop(human_gate_manager))

        # Apply context section permissions via skills policy override
        skills = self._get_skills_with_sections()

        _progress = progress_callback
        _tool_event = tool_event_callback
        if hooks:
            composite = _CompositeHook(hooks)
            _hook_ctx = AgentHookContext()

            async def _hooked_progress(delta: str) -> None:
                await composite.on_stream(_hook_ctx, delta)
                if _progress:
                    await _progress(delta)

            _progress = _hooked_progress

        envelope = Envelope(
            session_key=session_key,
            channel="sdk",
            user_id=self._user_id,
            payload={"text": message},
        )
        result = await session_runner.dispatch(
            envelope,
            progress_callback=_progress,
            tool_event_callback=_tool_event,
            system_prompt=system_prompt,
        )
        return RunResult(
            content=result.final_content or "",
            stop_reason=result.stop_reason,
            tools_used=result.tools_used,
            messages=result.messages,
        )

    async def _build_messages(
        self,
        user_message: str,
        *,
        system_prompt: str | None,
        context_messages: list[dict[str, Any]] | None,
        session_key: str,
    ) -> list[dict[str, Any]]:
        """Build the full message list for one stateless run."""
        if system_prompt is not None:
            msgs: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
            if context_messages:
                msgs.extend(context_messages)
            msgs.append({"role": "user", "content": user_message})
            return msgs

        try:
            from sagentclaw.agent.context import BuildContext, ContextBuilder
            from sagentclaw.workspace.resolver import parse_session_key

            parts = parse_session_key(session_key)
            channel, uid, sid = parts if len(parts) == 3 else ("sdk", self._user_id, session_key)

            builder = ContextBuilder(
                self._workspace,
                skills=self._skills,
                max_recent_history=self._context_max_recent_history,
                max_history_chars=self._context_max_history_chars,
            )
            build_ctx = BuildContext(
                history=list(context_messages or []),
                user_message=user_message,
                user_id=uid,
                channel=channel,
                session_id=sid,
            )
            return await builder.build_messages(build_ctx)
        except Exception:
            pass

        # Fallback: minimal message list when ContextBuilder fails
        msgs: list[dict[str, Any]] = []
        if context_messages:
            msgs.extend(context_messages)
        msgs.append({"role": "user", "content": user_message})
        return msgs

    def _copy(self) -> SAgent:
        """Shallow copy for builder methods; registry gets its own independent dict."""
        new = object.__new__(SAgent)
        new._provider = self._provider
        new._model = self._model
        new._workspace = self._workspace
        new._registry = self._registry.copy()
        new._skills = self._skills
        new._max_iterations = self._max_iterations
        new._max_tool_result_chars = self._max_tool_result_chars
        new._context_max_recent_history = self._context_max_recent_history
        new._context_max_history_chars = self._context_max_history_chars
        new._concurrent_tools = self._concurrent_tools
        new._user_id = self._user_id
        new._restrict_to_workspace = self._restrict_to_workspace
        new._session_factory = self._session_factory
        new._enable_orchestration = self._enable_orchestration
        new._human_gate_handler = self._human_gate_handler
        new._context_sections = dict(self._context_sections)
        new._runner = self._runner
        # Each copy gets its own event_bus and human_gate_manager
        new._event_bus = None
        new._human_gate_manager = None
        return new

    def _get_event_bus(self) -> EventBus:
        if self._event_bus is None:
            self._event_bus = EventBus()
        return self._event_bus

    def _get_human_gate_manager(self) -> HumanGateManager | None:
        if self._human_gate_handler is None:
            return None
        if self._human_gate_manager is None:
            self._human_gate_manager = HumanGateManager()
        return self._human_gate_manager

    def _get_skills_with_sections(self) -> SkillsLoader:
        """Return skills loader, applying context_sections overrides if any."""
        if not self._context_sections:
            return self._skills
        # Wrap the existing skills loader with a policy that respects overrides.
        # We do this by subclassing SkillsLoader inline to override the one method.
        sections = dict(self._context_sections)
        base = self._skills

        class _PatchedSkills(SkillsLoader):
            def context_section_enabled(self, user_id: str, section: str) -> bool:
                if section in sections:
                    return sections[section]
                return base.context_section_enabled(user_id, section)

        patched = object.__new__(_PatchedSkills)
        patched.__dict__.update(base.__dict__)
        return patched

    async def _run_human_gate_loop(self, manager: HumanGateManager) -> None:
        """Background loop: forward pending human gates to the registered handler."""
        handler = self._human_gate_handler
        if handler is None:
            return
        while True:
            await asyncio.sleep(0.2)
            for gate_id in list(manager.pending_gate_ids()):
                # The gate is already waiting in manager._pending; call handler
                # and resolve it.  We create a task per gate so they run concurrently.
                asyncio.ensure_future(self._handle_one_gate(manager, gate_id, handler))

    async def _handle_one_gate(
        self,
        manager: HumanGateManager,
        gate_id: str,
        handler: HumanGateHandler,
    ) -> None:
        """Call the user's handler for one gate and resolve it."""
        # Build a minimal request from what we know (gate is already pending)
        request = HumanGateRequest(
            gate_id=gate_id,
            reason=f"Gate {gate_id} requires approval",
            goal_summary="",
            current_understanding_summary="",
        )
        try:
            response = await handler(request)
            manager.resolve(response)
        except Exception:
            manager.resolve(HumanGateResponse(gate_id=gate_id, resolution="rejected"))

    @staticmethod
    async def _forward_events(
        queue: asyncio.Queue[OrchestratorEvent],
        callback: Callable[[OrchestratorEvent], Any],
    ) -> None:
        """Forward events from queue to callback until cancelled.

        On cancellation, drains any already-queued events before exiting so
        the caller's callback receives orchestrator_completed even if the
        forwarder is cancelled right after orchestration finishes.
        """
        try:
            while True:
                event = await queue.get()
                result = callback(event)
                if asyncio.iscoroutine(result):
                    await result
        except asyncio.CancelledError:
            # Drain remaining events that were queued before cancellation
            while not queue.empty():
                try:
                    event = queue.get_nowait()
                    result = callback(event)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:
                    break


# ---------------------------------------------------------------------------
# Composite hook (runs multiple hooks in sequence)
# ---------------------------------------------------------------------------

class _CompositeHook(AgentHook):
    def __init__(self, hooks: list[AgentHook]) -> None:
        self._hooks = hooks

    def wants_streaming(self) -> bool:
        return any(h.wants_streaming() for h in self._hooks)

    async def before_iteration(self, ctx: AgentHookContext) -> None:
        for h in self._hooks:
            await h.before_iteration(ctx)

    async def before_execute_tools(self, ctx: AgentHookContext) -> None:
        for h in self._hooks:
            await h.before_execute_tools(ctx)

    async def after_iteration(self, ctx: AgentHookContext) -> None:
        for h in self._hooks:
            await h.after_iteration(ctx)

    async def on_stream(self, ctx: AgentHookContext, delta: str) -> None:
        for h in self._hooks:
            await h.on_stream(ctx, delta)

    async def on_stream_end(self, ctx: AgentHookContext, *, resuming: bool = False) -> None:
        for h in self._hooks:
            await h.on_stream_end(ctx, resuming=resuming)

    def finalize_content(self, ctx: AgentHookContext, content: str | None) -> str:
        result = content
        for h in self._hooks:
            result = h.finalize_content(ctx, result) or result
        return result or ""


# ---------------------------------------------------------------------------
# Convenience re-exports
# ---------------------------------------------------------------------------

__all__ = [
    "SAgent",
    "RunResult",
    "AgentHook",
    "AgentHookContext",
]
