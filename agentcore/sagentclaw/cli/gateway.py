"""Gateway: unified entrypoint that combines HTTP API + optional Redis worker.

Replaces the split between ``serve`` (HTTP only) and ``run`` (Redis worker only).
Both share the same provider, tool_registry, cron, and dream instances.

Architecture:

    GatewayDeps  — shared layer: provider, tool_registry, cron, dream
         |
         +-- HTTP入口  (aiohttp, always on)
         +-- Redis入口 (ConsumerGroup + SessionLanes, optional — skipped when
                        redis_url is absent or Redis is unreachable at startup)
"""

from __future__ import annotations

import asyncio
import hashlib
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from sagentclaw.agent.audit import AuditLog
from sagentclaw.agent.autocompact import AutoCompactScheduler
from sagentclaw.agent.dream import DreamConsolidator, DreamScheduler
from sagentclaw.agent.runner import RunnerDeps, SessionRunner
from sagentclaw.agent.skills import SkillsLoader, builtin_skills_dir
from sagentclaw.agent.orchestrator.event_bus import EventBus
from sagentclaw.agent.subagent import SubagentManager
from sagentclaw.agent.tools import default_tool_registry
from sagentclaw.agent.tools.cron import CronTool
from sagentclaw.agent.tools.orchestrate import OrchestrateTool
from sagentclaw.api import APIConfig, APIDeps, create_app
from sagentclaw.bus.envelope import Envelope
from sagentclaw.config.schema import Settings
from sagentclaw.cron.service import CronService
from sagentclaw.cron.types import CronJob
from sagentclaw.heartbeat.service import HeartbeatService
from sagentclaw.providers import LLMProvider
from sagentclaw.users.db import create_users_engine, make_session_factory
from sagentclaw.users.permissions import PermissionPolicy
from sagentclaw.users.registry import UserRegistry
from sagentclaw.workspace.resolver import WorkspaceResolver, make_session_key, parse_session_key


def shard_for(session_key: str, instance_count: int) -> int:
    """Stable shard id used to route a session_key to exactly one worker."""
    digest = hashlib.sha1(session_key.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % instance_count


@dataclass
class GatewayDeps:
    """All shared runtime dependencies, independent of transport."""

    settings: Settings
    provider: LLMProvider
    session_factory: Any
    policy: PermissionPolicy
    user_registry: UserRegistry
    workspace_resolver: WorkspaceResolver
    audit: AuditLog
    tool_registry: Any  # PermissionAwareRegistry
    cron_service: CronService
    cron_tool: CronTool
    session_runner: SessionRunner
    subagent_manager: SubagentManager
    skills_loader: SkillsLoader | None = None
    dream_scheduler: DreamScheduler | None = None
    heartbeat_service: HeartbeatService | None = None
    autocompact_scheduler: AutoCompactScheduler | None = None
    # Real-time event bus for multi-agent visualization
    event_bus: Any | None = None
    # Redis-specific — None when running without Redis
    bus: Any | None = None
    invalidation: Any | None = None
    consumer: Any | None = None
    lanes: Any | None = None

    async def run(self) -> None:
        """Start all services and run the Redis consumer until stopped."""
        if self.invalidation is not None:
            await self.invalidation.start()
        if self.dream_scheduler is not None:
            await self.dream_scheduler.start()
        if self.heartbeat_service is not None:
            await self.heartbeat_service.start()
        if self.autocompact_scheduler is not None:
            await self.autocompact_scheduler.start()
        await self.cron_service.start()
        try:
            if self.consumer is not None:
                await self.consumer.run()
        finally:
            if self.lanes is not None:
                await self.lanes.drain_and_close()
            self.cron_service.stop()
            if self.heartbeat_service is not None:
                self.heartbeat_service.stop()
            if self.dream_scheduler is not None:
                await self.dream_scheduler.stop()
            if self.autocompact_scheduler is not None:
                await self.autocompact_scheduler.stop()
            if self.invalidation is not None:
                await self.invalidation.stop()

    async def stop(self) -> None:
        """Signal the Redis consumer to stop."""
        if self.consumer is not None:
            self.consumer.stop()


def build_gateway_deps(
    settings: Settings,
    provider: LLMProvider,
    *,
    redis_client: Any | None = None,
    with_bus: bool = True,
) -> GatewayDeps:
    """Assemble all shared dependencies.

    ``with_bus=False`` skips bus/consumer/lanes construction entirely
    (useful for pure-HTTP deployments or tests).
    The bus backend (asyncio or redis) is selected from ``settings.bus_backend``.
    """
    workspace_root = Path(settings.workspace_root).expanduser()

    engine = create_users_engine(settings.users_db_path)
    factory = make_session_factory(engine)
    user_registry = UserRegistry(factory)

    invalidation = None
    bus = None
    if with_bus:
        if redis_client is not None:
            # Caller supplied an explicit client (e.g. fakeredis in tests).
            from sagentclaw.bus.redis_bus import RedisBus
            bus = RedisBus(redis_client)
            if settings.bus_backend == "redis":
                from sagentclaw.bus.invalidation import RedisInvalidationBus
                invalidation = RedisInvalidationBus(redis_client)
                policy: PermissionPolicy = PermissionPolicy(factory, invalidation_bus=invalidation, cache_ttl=settings.permission_cache_ttl_s)  # type: ignore[arg-type]
            else:
                policy = PermissionPolicy(factory, cache_ttl=settings.permission_cache_ttl_s)
        else:
            from sagentclaw.bus.factory import create_bus
            bus, _redis_client = create_bus(settings)
            if settings.bus_backend == "redis" and _redis_client is not None:
                from sagentclaw.bus.invalidation import RedisInvalidationBus
                invalidation = RedisInvalidationBus(_redis_client)
                policy = PermissionPolicy(factory, invalidation_bus=invalidation, cache_ttl=settings.permission_cache_ttl_s)  # type: ignore[arg-type]
            else:
                policy = PermissionPolicy(factory, cache_ttl=settings.permission_cache_ttl_s)
    else:
        policy = PermissionPolicy(factory, cache_ttl=settings.permission_cache_ttl_s)

    workspace_resolver = WorkspaceResolver(workspace_root)
    audit = AuditLog(workspace_root)
    from sagentclaw.config.paths import reset_active_workspace, set_active_workspace

    token = set_active_workspace(workspace_root / "_runtime")
    try:
        tool_registry = default_tool_registry(policy=policy)
    finally:
        reset_active_workspace(token)

    # Replace the default ExecTool with one configured from settings
    from sagentclaw.agent.tools.shell import ExecTool as _ExecTool
    ec = settings.exec_tool
    if ec.enable:
        tool_registry.unregister("exec")
        tool_registry.register(_ExecTool(
            timeout=ec.timeout,
            sandbox=ec.sandbox,
            path_append=ec.path_append,
            allow_patterns=list(ec.allow_patterns),
            deny_patterns=list(ec.deny_patterns),
            allowed_env_keys=list(ec.allowed_env_keys),
            restrict_to_workspace=settings.restrict_to_workspace,
        ))
    else:
        tool_registry.unregister("exec")

    if settings.aiops.enabled:
        from sagentclaw.agent.tools.aiops import PrometheusQueryTool, PrometheusRangeQueryTool

        tool_registry.unregister("prometheus_query")
        tool_registry.register(PrometheusQueryTool(settings.aiops.prometheus))
        tool_registry.unregister("prometheus_range_query")
        tool_registry.register(PrometheusRangeQueryTool(settings.aiops.prometheus))
    else:
        tool_registry.unregister("prometheus_query")
        tool_registry.unregister("prometheus_range_query")

    # Skills
    skills_loader: SkillsLoader | None = None
    try:
        skills_loader = SkillsLoader(builtin_dir=builtin_skills_dir(), policy=policy)
    except Exception:
        pass

    # CronService + CronTool
    cron_store_path = workspace_root / "_cron" / "jobs.json"
    cron_service = CronService(store_path=cron_store_path)
    cron_tool = CronTool(cron_service)

    # SessionRunner (shared by both HTTP and Redis transports)
    runner_deps = RunnerDeps(
        provider=provider,
        model=settings.default_model or "mock",
        tool_registry=tool_registry,
        workspace_resolver=workspace_resolver,
        session_factory=factory,
        settings=settings,
        bus=bus,
        audit=audit,
        skills=skills_loader,
        restrict_to_workspace=settings.restrict_to_workspace,
        autocompact_max_messages=settings.autocompact_max_messages if settings.autocompact_enabled else 0,
        autocompact_recent_messages=settings.autocompact_recent_messages,
    )
    session_runner = SessionRunner(runner_deps)

    # Wire cron on_job callback
    async def _on_cron_job(job: CronJob) -> None:
        payload = job.payload
        channel = payload.channel or "cron"
        to = payload.to or "system"
        session_key = payload.session_key or make_session_key(channel, to, "cron")
        token = cron_tool.set_cron_context(True)
        try:
            env = Envelope(
                session_key=session_key,
                channel=channel,
                user_id=to,
                payload={"text": payload.message},
            )
            await session_runner.dispatch(env)
        finally:
            cron_tool.reset_cron_context(token)

    cron_service.on_job = _on_cron_job
    tool_registry.register(cron_tool)

    # EventBus for real-time multi-agent visualization
    event_bus = EventBus()

    # OrchestrateTool — the single multi-agent entry point for the main agent.
    # Must be registered BEFORE building subagent_tool_registry so the copy
    # can unregister it from the subagent-facing registry.
    orchestrate_tool = OrchestrateTool(session_runner)
    tool_registry.register(orchestrate_tool)

    # Build a restricted tool registry for subagents — no orchestrate/spawn/collect
    # to prevent recursive orchestration and keep subagents as pure workers.
    subagent_tool_registry = tool_registry.copy()
    for _name in ("orchestrate", "spawn", "collect"):
        subagent_tool_registry.unregister(_name)

    # SubagentManager (used internally by Orchestrator only)
    subagent_manager = SubagentManager(
        provider,
        model=settings.default_model or "mock",
        tool_registry=subagent_tool_registry,
        settings=settings,
        max_concurrent_subagents=settings.subagent_max_concurrent,
        event_bus=event_bus,
    )

    # Inject subagent_manager and event_bus back into runner_deps so orchestrate() can reuse them.
    runner_deps.subagent_manager = subagent_manager
    runner_deps.event_bus = event_bus

    # Wire MessageTool send_callback (no-op when bus is absent)
    from sagentclaw.agent.tools.message import MessageTool
    from sagentclaw.bus.events import OutboundMessage

    message_tool = tool_registry.get("message")
    if isinstance(message_tool, MessageTool) and bus is not None:
        from sagentclaw.bus.redis_bus import stream_outbound

        async def _message_send(msg: OutboundMessage) -> None:
            from sagentclaw.bus.envelope import Envelope
            out_env = Envelope(
                session_key=f"{msg.channel}:{msg.chat_id}:message",
                channel=msg.channel,
                user_id=msg.chat_id,
                payload={
                    "text": msg.content,
                    "media": msg.media,
                    "buttons": msg.buttons,
                    **msg.metadata,
                },
            )
            await bus.publish(stream_outbound(msg.channel), out_env)

        message_tool.set_send_callback(_message_send)

    # Dream scheduler (only on instance 0 to avoid duplicate sweeps)
    dream_scheduler: DreamScheduler | None = None
    if settings.dream_enabled and settings.instance_id == 0:
        consolidator = DreamConsolidator(
            provider=provider,
            model=settings.default_model or "mock",
            min_unprocessed=settings.dream_min_unprocessed,
            max_events_per_run=settings.dream_max_events_per_run,
        )
        dream_scheduler = DreamScheduler(
            consolidator,
            workspace_root,
            interval_s=settings.dream_interval_s,
            startup_delay_s=settings.dream_startup_delay_s,
        )

    # AutoCompact scheduler (only on instance 0)
    autocompact_scheduler: AutoCompactScheduler | None = None
    if settings.autocompact_enabled and settings.instance_id == 0:
        autocompact_scheduler = AutoCompactScheduler(
            provider=provider,
            model=settings.default_model or "mock",
            workspace_root=workspace_root,
            session_factory=factory,
            max_messages=settings.autocompact_max_messages,
            recent_messages=settings.autocompact_recent_messages,
            interval_s=settings.autocompact_interval_s,
            startup_delay_s=settings.autocompact_startup_delay_s,
        )

    # Heartbeat service (only on instance 0)
    heartbeat_service: HeartbeatService | None = None
    if settings.heartbeat_enabled and settings.instance_id == 0:

        async def _on_heartbeat_execute(tasks: str, channel: str, user_id: str) -> str | None:
            hb_session_key = make_session_key(channel, user_id, "heartbeat")
            cron_tool.set_context(channel=channel, chat_id=user_id, session_key=hb_session_key)
            env = Envelope(
                session_key=hb_session_key,
                channel=channel,
                user_id=user_id,
                payload={"text": tasks},
            )
            result = await session_runner.dispatch(env)
            return result.final_content or None

        async def _on_heartbeat_notify(
            response: str, channel: str, user_id: str, session_key: str
        ) -> None:
            if bus is not None:
                from sagentclaw.bus.redis_bus import stream_outbound
                out_env = Envelope(
                    session_key=session_key,
                    channel=channel,
                    user_id=user_id,
                    payload={"text": response, "session_id": "heartbeat"},
                )
                await bus.publish(stream_outbound(channel), out_env)

        heartbeat_service = HeartbeatService(
            workspace_root=workspace_root,
            provider=provider,
            model=settings.default_model or "mock",
            on_execute=_on_heartbeat_execute,
            on_notify=_on_heartbeat_notify,
            interval_s=settings.heartbeat_interval_s,
            enabled=settings.heartbeat_enabled,
            timezone=settings.heartbeat_timezone,
        )

    # Bus consumer + lanes (optional)
    consumer = None
    lanes = None
    if with_bus and bus is not None:
        from sagentclaw.bus.consumer import ConsumerGroup, make_consumer_name
        from sagentclaw.bus.redis_bus import STREAM_INBOUND, group_inbound
        from sagentclaw.session.lanes import SessionLanes

        async def _lane_handler(envelope: Envelope) -> None:
            try:
                channel, user_id, _ = parse_session_key(envelope.session_key)
                cron_tool.set_context(
                    channel=channel,
                    chat_id=user_id,
                    session_key=envelope.session_key,
                )
            except Exception:
                pass
            await session_runner.dispatch(envelope)

        lanes = SessionLanes(_lane_handler, idle_ttl_s=300.0)

        async def _inbound_handler(envelope: Envelope) -> None:
            if settings.bus_backend == "redis":
                shard = shard_for(envelope.session_key, settings.instance_count)
                if shard != settings.instance_id:
                    logger.debug(
                        "shard mismatch: session_key={} shard={} worker={}",
                        envelope.session_key, shard, settings.instance_id,
                    )
                    return
            await lanes.submit(envelope)

        consumer = ConsumerGroup(
            bus,
            stream=STREAM_INBOUND,
            group=group_inbound(),
            consumer=make_consumer_name(prefix=f"worker-{settings.instance_id}"),
            handler=_inbound_handler,
            max_retries=settings.consumer_max_retries,
            claim_idle_ms=settings.consumer_claim_idle_ms,
            claim_interval_s=settings.consumer_claim_interval_s,
        )

    return GatewayDeps(
        settings=settings,
        provider=provider,
        session_factory=factory,
        policy=policy,
        user_registry=user_registry,
        workspace_resolver=workspace_resolver,
        audit=audit,
        tool_registry=tool_registry,
        cron_service=cron_service,
        cron_tool=cron_tool,
        session_runner=session_runner,
        subagent_manager=subagent_manager,
        skills_loader=skills_loader,
        dream_scheduler=dream_scheduler,
        heartbeat_service=heartbeat_service,
        autocompact_scheduler=autocompact_scheduler,
        event_bus=event_bus,
        bus=bus,
        invalidation=invalidation,
        consumer=consumer,
        lanes=lanes,
    )


def build_http_app(deps: GatewayDeps) -> Any:
    """Build the aiohttp Application wired to GatewayDeps."""
    from aiohttp import web

    settings = deps.settings
    api_config = APIConfig(
        host=settings.api.host,
        port=settings.api.port,
        timeout=settings.api.timeout,
        model_name=settings.default_model or "sagentclaw",
        max_file_size_bytes=settings.api_max_file_size_mb * 1024 * 1024,
        client_max_size_bytes=settings.api_client_max_size_mb * 1024 * 1024,
    )
    api_deps = APIDeps(
        provider=deps.provider,
        model=settings.default_model or "",
        tool_registry=deps.tool_registry,
        workspace_resolver=deps.workspace_resolver,
        session_factory=deps.session_factory,
        user_registry=deps.user_registry,
        permissions=deps.policy,
        settings=settings,
        skills=deps.skills_loader,
        audit=deps.audit,
        event_bus=deps.event_bus,
    )
    http_app = create_app(api_deps, api_config)
    http_app["cron_tool"] = deps.cron_tool
    http_app["subagent_manager"] = deps.subagent_manager

    # --- 钉钉渠道 ---
    dt_config = settings.dingtalk
    dingtalk_channel: Any | None = None
    dingtalk_forwarder: Any | None = None
    dingtalk_stream_consumer: Any | None = None

    if dt_config.enabled and deps.bus is not None:
        from sagentclaw.channels.dingtalk import (
            DingTalkChannel,
            DingTalkOutboundForwarder,
            DingTalkStreamConsumer,
            handle_dingtalk_webhook,
        )
        from sagentclaw.channels.gateway import InboundGateway
        from sagentclaw.users.asyncio import AsyncIdentityResolver
        from sagentclaw.users.identity import IdentityResolver

        dingtalk_channel = DingTalkChannel({
            "app_key": dt_config.app_key,
            "app_secret": dt_config.app_secret,
            "webhook_token": dt_config.webhook_token,
            "robot_code": dt_config.robot_code,
            "mode": dt_config.mode,
        })

        # InboundGateway — 身份解析 + 发布到 bus:inbound
        id_resolver = IdentityResolver(
            deps.session_factory,
            deps.user_registry,
            auto_register=deps.settings.auto_register_enabled,
        )
        async_resolver = AsyncIdentityResolver(id_resolver)
        inbound_gateway = InboundGateway(deps.bus, async_resolver)

        http_app["dingtalk_channel"] = dingtalk_channel
        http_app["inbound_gateway"] = inbound_gateway

        # 按模式注册入站通道
        if dt_config.mode == "webhook":
            # Webhook 模式：注册 HTTP 端点（需要公网 IP 或内网穿透）
            webhook_path = dt_config.webhook_path.lstrip("/")
            http_app.router.add_post(f"/{webhook_path}", handle_dingtalk_webhook)
            logger.info("钉钉 Webhook 路由已注册: POST /{}", webhook_path)
        else:
            # Stream 模式：WebSocket 长连接（不需要公网 IP）
            dingtalk_stream_consumer = DingTalkStreamConsumer(
                channel=dingtalk_channel,
                app_key=dt_config.app_key,
                app_secret=dt_config.app_secret,
                robot_code=dt_config.robot_code,
                gw_publish=inbound_gateway.publish,
            )

        # 出站转发器（两种模式共用）
        dingtalk_forwarder = DingTalkOutboundForwarder(dingtalk_channel, deps.bus)

    async def _start(app: web.Application) -> None:  # noqa: ARG001
        if deps.invalidation is not None:
            await deps.invalidation.start()
        await deps.cron_service.start()
        if deps.dream_scheduler is not None:
            await deps.dream_scheduler.start()
        if deps.heartbeat_service is not None:
            await deps.heartbeat_service.start()
        if deps.autocompact_scheduler is not None:
            await deps.autocompact_scheduler.start()
        if deps.consumer is not None:
            asyncio.create_task(deps.consumer.run(), name="bus-consumer")
            logger.info("Bus consumer started")
        # 启动钉钉渠道
        if dingtalk_channel is not None:
            await dingtalk_channel.start()
        if dingtalk_stream_consumer is not None:
            await dingtalk_stream_consumer.start()
        if dingtalk_forwarder is not None:
            await dingtalk_forwarder.start()

    async def _stop(app: web.Application) -> None:  # noqa: ARG001
        if deps.consumer is not None:
            deps.consumer.stop()
        if deps.lanes is not None:
            await deps.lanes.drain_and_close()
        deps.cron_service.stop()
        if deps.heartbeat_service is not None:
            deps.heartbeat_service.stop()
        if deps.dream_scheduler is not None:
            await deps.dream_scheduler.stop()
        if deps.autocompact_scheduler is not None:
            await deps.autocompact_scheduler.stop()
        if deps.invalidation is not None:
            await deps.invalidation.stop()
        # 停止钉钉渠道
        if dingtalk_forwarder is not None:
            await dingtalk_forwarder.stop()
        if dingtalk_stream_consumer is not None:
            await dingtalk_stream_consumer.stop()
        if dingtalk_channel is not None:
            await dingtalk_channel.stop()

    http_app.on_startup.append(_start)
    http_app.on_cleanup.append(_stop)
    return http_app


async def run_forever_redis(deps: GatewayDeps) -> None:
    """Run Redis-only mode (no HTTP) with SIGTERM/SIGINT graceful shutdown."""
    if deps.consumer is None:
        raise RuntimeError("No bus consumer configured — build with with_bus=True")

    loop = asyncio.get_running_loop()

    def _signal_handler() -> None:
        logger.info("signal received; draining gateway")
        asyncio.create_task(deps.stop())

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _signal_handler)
        except NotImplementedError:
            continue

    await deps.run()
