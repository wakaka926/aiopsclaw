"""SAgentClaw HTTP API — OpenAI-compatible endpoints.

Architecture mirrors the sagentclaw reference:
- server.py: /v1/chat/completions, /v1/models, /v1/sessions, /v1/me, /health
- files.py: /v1/files/* workspace file management

Auth: Authorization: Bearer <user_id> header.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from aiohttp import web

from sagentclaw.agent.audit import AuditLog
from sagentclaw.agent.skills import SkillsLoader
from sagentclaw.agent.tools import ToolRegistry
from sagentclaw.config.schema import Settings
from sagentclaw.providers import LLMProvider
from sagentclaw.users.permissions import PermissionPolicy
from sagentclaw.users.registry import UserRegistry
from sagentclaw.workspace.resolver import WorkspaceResolver


@dataclass
class APIConfig:
    """Configuration for the HTTP API server."""

    host: str = "127.0.0.1"
    port: int = 8900
    timeout: float = 1200.0
    model_name: str = "sagentclaw"
    max_file_size_bytes: int = 50 * 1024 * 1024
    client_max_size_bytes: int = 100 * 1024 * 1024


@dataclass
class APIDeps:
    """Shared dependencies injected into the aiohttp app context."""

    provider: LLMProvider
    model: str
    tool_registry: ToolRegistry
    workspace_resolver: WorkspaceResolver
    session_factory: Any
    user_registry: UserRegistry
    permissions: PermissionPolicy
    settings: Settings | None = None
    skills: SkillsLoader | None = None
    audit: AuditLog | None = None
    event_bus: Any | None = None


def create_app(
    deps: APIDeps,
    config: APIConfig | None = None,
) -> web.Application:
    """Build the aiohttp Application with all routes registered."""
    from sagentclaw.aiops.incidents import IncidentStore, default_incident_store_path
    from sagentclaw.api.aiops import register_routes as register_aiops_routes
    from sagentclaw.api.admin import register_routes as register_admin_routes
    from sagentclaw.api.files import register_routes as register_file_routes
    from sagentclaw.api.server import register_routes as register_server_routes

    cfg = config or APIConfig()
    app = web.Application(client_max_size=cfg.client_max_size_bytes)

    app["deps"] = deps
    app["config"] = cfg
    app["session_locks"] = {}
    app["running_chats"] = {}
    app["model_name"] = cfg.model_name
    app["request_timeout"] = cfg.timeout
    app["event_bus"] = deps.event_bus
    if deps.settings is not None and deps.settings.aiops.enabled:
        incident_path = (
            deps.settings.aiops.incident_store_path
            or default_incident_store_path(deps.settings.workspace_root)
        )
        app["aiops_incident_store"] = IncidentStore(incident_path)

    register_server_routes(app)
    register_file_routes(app)
    if app.get("aiops_incident_store") is not None:
        register_aiops_routes(app)
    register_admin_routes(app)

    return app


def extract_user_id(request: web.Request) -> str | None:
    """Extract user identity from Authorization: Bearer <token> header."""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        token = auth[7:].strip()
        return token if token else None
    return None


def require_user(request: web.Request) -> str:
    """Extract and validate user_id; raises HTTPUnauthorized if missing."""
    user_id = extract_user_id(request)
    if not user_id:
        raise web.HTTPUnauthorized(
            text='{"error":{"message":"missing Authorization header","type":"invalid_request_error","code":401}}',
            content_type="application/json",
        )
    return user_id


def error_json(status: int, message: str, err_type: str = "invalid_request_error") -> web.Response:
    """Standard error response matching OpenAI format."""
    return web.json_response(
        {"error": {"message": message, "type": err_type, "code": status}},
        status=status,
    )


def get_session_lock(app: web.Application, session_key: str) -> asyncio.Lock:
    """Get or create a per-session lock."""
    locks = app["session_locks"]
    if session_key not in locks:
        locks[session_key] = asyncio.Lock()
    return locks[session_key]
