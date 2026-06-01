"""Pydantic-settings schema (JSON-based).

Precedence for values: defaults < JSON file < environment variables < CLI
overrides. JSON is loaded by :mod:`sagentclaw.config.loader`; env vars are
honoured automatically via :class:`pydantic_settings.BaseSettings`.

The module also carries the tool-specific config shapes ported from
sagentclaw (``WebSearchConfig`` / ``WebFetchConfig`` / ``ExecToolConfig`` /
``MCPServerConfig``) so ported tool constructors can import them at the
familiar path.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Base(BaseModel):
    """Shared pydantic model base for sagentclaw-ported tool configs."""

    model_config = ConfigDict(extra="ignore")


class WebSearchConfig(Base):
    """Web search tool configuration (ported from sagentclaw)."""

    provider: str = "duckduckgo"
    api_key: str = ""
    base_url: str = ""
    max_results: int = 5
    timeout: int = 30


class WebFetchConfig(Base):
    """Web fetch tool configuration (ported from sagentclaw)."""

    use_jina_reader: bool = True


class WebToolsConfig(Base):
    """Web tools configuration (ported from sagentclaw)."""

    enable: bool = True
    proxy: str | None = None
    user_agent: str | None = None
    search: WebSearchConfig = Field(default_factory=WebSearchConfig)
    fetch: WebFetchConfig = Field(default_factory=WebFetchConfig)


class ExecToolConfig(Base):
    """Shell exec tool configuration (ported from sagentclaw)."""

    enable: bool = True
    timeout: int = 60
    path_append: str = ""
    sandbox: str = ""
    allowed_env_keys: list[str] = Field(default_factory=list)
    allow_patterns: list[str] = Field(default_factory=list)
    deny_patterns: list[str] = Field(default_factory=list)


class MCPServerConfig(Base):
    """MCP server connection configuration (ported from sagentclaw)."""

    type: Literal["stdio", "sse", "streamableHttp"] | None = None
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    timeout: int = 30
    disabled: bool = False
    always_allow: list[str] = Field(default_factory=list, alias="alwaysAllow")


class DingTalkChannelConfig(Base):
    """钉钉渠道配置。

    支持两种接入模式:
    - ``stream``（推荐）: 使用 WebSocket 长连接，**不需要公网 IP**，支持双向通信
    - ``webhook``: 使用出站机器人 HTTP Webhook，**需要公网 IP** 或内网穿透
    """

    enabled: bool = Field(
        default=False,
        description="是否启用钉钉渠道。",
    )
    mode: Literal["stream", "webhook"] = Field(
        default="stream",
        description=(
            "接入模式。stream=WebSocket 长连接（无需公网IP，推荐）；"
            "webhook=HTTP出站机器人（需公网IP或内网穿透）。"
        ),
    )
    app_key: str = Field(
        default="",
        description="钉钉应用的 AppKey（Stream 模式和 API 主动推送都需要）。",
    )
    app_secret: str = Field(
        default="",
        description="钉钉应用的 AppSecret。",
    )
    robot_code: str = Field(
        default="",
        description="钉钉机器人编码（robotCode），Stream 模式必需。在钉钉开放平台应用的机器人配置中获取。",
    )
    webhook_token: str = Field(
        default="",
        description="(webhook模式) 钉钉出站机器人的签名校验令牌。",
    )
    webhook_path: str = Field(
        default="/v1/channels/dingtalk/webhook",
        description="(webhook模式) Webhook HTTP 路径。",
    )


class AIOpsPrometheusConfig(Base):
    """Prometheus connection used by AIOps read-only diagnostic tools."""

    base_url: str = Field(
        default="",
        description="Prometheus base URL, for example https://prometheus.example.com.",
    )
    bearer_token: str = Field(
        default="",
        description="Optional bearer token for Prometheus HTTP API.",
    )
    timeout: int = Field(
        default=30,
        ge=1,
        description="Prometheus HTTP timeout in seconds.",
    )
    allowed_cidrs: list[str] = Field(
        default_factory=list,
        description=(
            "Explicit CIDRs allowed to bypass SSRF private-address blocking for this "
            "Prometheus endpoint only, for example ['192.168.3.7/32']."
        ),
    )


class AIOpsConfig(Base):
    """AIOps incident intake and diagnostic connector settings."""

    enabled: bool = Field(
        default=True,
        description="If true, register AIOps incident APIs and tools.",
    )
    alertmanager_webhook_token: str = Field(
        default="",
        description=(
            "Optional shared secret for Alertmanager webhooks. When set, callers must send "
            "X-SAgentClaw-AIOps-Token with this value."
        ),
    )
    incident_store_path: Path | None = Field(
        default=None,
        description="Optional JSONL file for AIOps incidents. Defaults to workspace_root/_aiops/incidents.jsonl.",
    )
    prometheus: AIOpsPrometheusConfig = Field(default_factory=AIOpsPrometheusConfig)


class ProviderEntry(Base):
    """Per-provider credentials and overrides."""

    api_key: str | None = None
    api_base: str | None = None
    extra_headers: dict[str, str] | None = None
    extra_body: dict[str, Any] | None = None
    region: str | None = None
    profile: str | None = None


class ApiServerConfig(Base):
    """HTTP API server binding."""

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8900
    timeout: float = 1200.0


def _default_workspace_root() -> Path:
    return Path.home() / ".sagentclaw" / "workspaces"


def _default_users_db_path() -> Path:
    return Path.home() / ".sagentclaw" / "_users" / "registry.db"


def _default_log_file() -> Path:
    return Path.home() / ".sagentclaw" / "logs" / "sagentclaw.log"


class Settings(BaseSettings):
    """Runtime configuration for the SAgentClaw worker."""

    model_config = SettingsConfigDict(
        env_prefix="SAGENTCLAW_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Infrastructure
    bus_backend: Literal["asyncio", "redis"] = Field(
        default="asyncio",
        description=(
            "Message bus backend. 'asyncio' for single-process in-memory mode; "
            "'redis' for multi-worker mode backed by Redis Streams."
        ),
    )
    redis_url: str = Field(
        default="redis://localhost:6379/0",
        description="Redis connection URL used by the message bus (only when bus_backend='redis').",
    )

    # Workspace
    workspace_root: Path = Field(
        default_factory=_default_workspace_root,
        description="Root directory that holds per-user workspaces ({channel}/{user_id}/workspace).",
    )

    # Users / permissions (SQLite + SQLAlchemy; see Phase 1 of the plan)
    users_db_path: Path = Field(
        default_factory=_default_users_db_path,
        description="SQLite file that stores users, identities, permissions, and the session index.",
    )
    auto_register_enabled: bool = Field(
        default=True,
        description=(
            "If true, unknown (channel, external_id) pairs auto-create a user on first inbound "
            "message. Set false to require admin provisioning before a user can interact."
        ),
    )

    # LLM
    default_provider: str = Field(
        default="anthropic",
        description="Provider name used when a session does not override it.",
    )
    default_model: str | None = Field(
        default=None,
        description="Default model ID for the chosen provider.",
    )

    # Per-provider credentials, keyed by provider name (vllm, anthropic, ...)
    providers: dict[str, ProviderEntry] = Field(
        default_factory=dict,
        description="Per-provider credentials; falls back to environment variables when absent.",
    )

    # Worker / sharding
    instance_id: int = Field(
        default=0,
        ge=0,
        description="Zero-based index of this worker within the cluster.",
    )
    instance_count: int = Field(
        default=1,
        ge=1,
        description="Total number of worker instances used for session-key sharding.",
    )

    # HTTP API
    api: ApiServerConfig = Field(default_factory=ApiServerConfig)

    # Dream / memory consolidation
    dream_enabled: bool = Field(
        default=True,
        description="If true, run the periodic dream consolidator that distills history.jsonl into MEMORY.md.",
    )
    dream_interval_s: float = Field(
        default=600.0,
        ge=30.0,
        description="Seconds between dream sweeps across workspaces.",
    )
    dream_startup_delay_s: float = Field(
        default=30.0,
        ge=0.0,
        description="Delay before the first dream sweep after worker start.",
    )
    dream_min_unprocessed: int = Field(
        default=5,
        ge=1,
        description="Minimum new history entries before a workspace is consolidated.",
    )
    dream_max_events_per_run: int = Field(
        default=200,
        ge=1,
        description="Cap on history entries fed to the LLM in one dream run.",
    )

    # AutoCompact — session message compression
    autocompact_enabled: bool = Field(
        default=True,
        description="If true, compact session messages when they exceed autocompact_max_messages.",
    )
    autocompact_max_messages: int = Field(
        default=100,
        ge=10,
        description="Compact a session when its message count exceeds this threshold.",
    )
    autocompact_recent_messages: int = Field(
        default=8,
        ge=4,
        description="Number of recent messages always kept verbatim after compaction.",
    )
    autocompact_interval_s: float = Field(
        default=300.0,
        ge=30.0,
        description="Seconds between background autocompact sweeps across all workspaces.",
    )
    autocompact_startup_delay_s: float = Field(
        default=60.0,
        ge=0.0,
        description="Delay before the first autocompact sweep after worker start.",
    )

    # Heartbeat
    heartbeat_enabled: bool = Field(
        default=True,
        description="If true, periodically check each user's HEARTBEAT.md and execute active tasks.",
    )
    heartbeat_interval_s: int = Field(
        default=30 * 60,
        ge=60,
        description="Seconds between heartbeat sweeps across all user workspaces.",
    )
    heartbeat_timezone: str | None = Field(
        default=None,
        description="IANA timezone for heartbeat current-time display (e.g. 'Asia/Shanghai'). Defaults to server local time.",
    )

    # Agent security
    restrict_to_workspace: bool = Field(
        default=True,
        description="If true, shell exec and filesystem tools are confined to the session workspace directory.",
    )

    # Agent loop limits
    max_iterations: int = Field(
        default=10,
        ge=1,
        description="Maximum ReAct loop iterations per agent run.",
    )
    subagent_max_iterations: int = Field(
        default=8,
        ge=1,
        description="Maximum ReAct loop iterations for spawned subagents.",
    )
    subagent_max_concurrent: int = Field(
        default=3,
        ge=1,
        description="Maximum number of concurrently running subagents.",
    )
    concurrent_tools: bool = Field(
        default=True,
        description="启用后，只读且非独占的工具在同一轮中并发执行（asyncio.gather）。",
    )
    max_tool_result_chars: int = Field(
        default=16_000,
        ge=100,
        description="Maximum characters in a tool result before truncation.",
    )
    context_max_recent_history: int = Field(
        default=20,
        ge=1,
        description="Maximum number of recent history entries included in the system prompt.",
    )
    context_max_history_chars: int = Field(
        default=16_000,
        ge=100,
        description="Maximum characters of history text included in the system prompt.",
    )

    # LLM provider
    llm_request_timeout_s: float = Field(
        default=120.0,
        gt=0,
        description="HTTP request timeout in seconds for LLM provider calls.",
    )
    llm_responses_failure_threshold: int = Field(
        default=3,
        ge=1,
        description="Consecutive failures before the Responses API circuit breaker trips.",
    )
    llm_responses_probe_interval_s: float = Field(
        default=300.0,
        gt=0,
        description="Seconds between health probes after the Responses API circuit breaker trips.",
    )

    # Message bus consumer
    consumer_max_retries: int = Field(
        default=3,
        ge=0,
        description="Maximum delivery retries before an envelope is dead-lettered.",
    )
    consumer_claim_idle_ms: int = Field(
        default=30_000,
        ge=1000,
        description="Milliseconds of idle time before reclaiming an abandoned pending entry.",
    )
    consumer_claim_interval_s: float = Field(
        default=10.0,
        gt=0,
        description="Seconds between periodic reclaim sweeps.",
    )

    # Permission cache
    permission_cache_ttl_s: float = Field(
        default=30.0,
        gt=0,
        description="Seconds to cache per-user permission decisions.",
    )

    # HTTP API file limits
    api_max_file_size_mb: int = Field(
        default=50,
        ge=1,
        description="Maximum file size in MB for workspace file upload/read operations.",
    )
    api_client_max_size_mb: int = Field(
        default=100,
        ge=1,
        description="Maximum HTTP request body size in MB for the API server.",
    )

    # Channel configuration
    dingtalk: DingTalkChannelConfig = Field(
        default_factory=DingTalkChannelConfig,
        description="钉钉渠道配置（出站机器人）。",
    )
    aiops: AIOpsConfig = Field(
        default_factory=AIOpsConfig,
        description="AIOps incident intake and observability connector settings.",
    )

    # Tool configuration
    web_tools: WebToolsConfig = Field(default_factory=WebToolsConfig)
    exec_tool: ExecToolConfig = Field(default_factory=ExecToolConfig)
    mcp_servers: dict[str, MCPServerConfig] = Field(
        default_factory=dict,
        description="Named MCP server connections available to the agent.",
    )

    # Observability
    logger: bool = Field(
        default=True,
        description="Set false to disable all log output (stderr and file).",
    )
    log_level: str = Field(default="INFO")
    log_file: Path | None = Field(
        default_factory=_default_log_file,
        description="Optional rotating log file. Set empty string or null to disable file logging.",
    )

    def provider_config(self, name: str) -> ProviderEntry | None:
        """Return the configured credentials for *name*, or None."""
        return self.providers.get(name)

    def model_post_init(self, context: Any, /) -> None:
        if self.instance_id >= self.instance_count:
            raise ValueError(
                f"instance_id ({self.instance_id}) must be < instance_count ({self.instance_count})"
            )
