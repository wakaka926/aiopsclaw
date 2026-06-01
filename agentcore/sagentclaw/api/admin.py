"""Admin HTTP API — user, tool-permission, and skill-permission management.

All endpoints require the caller to be an admin user
(``is_admin=True`` on their ``User`` row). Auth is the same
``Authorization: Bearer <user_id>`` scheme used by the rest of the API.

Routes (all under ``/v1/admin``):

    Users
        GET    /v1/admin/users                          list all users
        POST   /v1/admin/users                          create user
        GET    /v1/admin/users/{user_id}                user detail + identities + sessions
        PATCH  /v1/admin/users/{user_id}                update status / display_name / is_admin
        DELETE /v1/admin/users/{user_id}                disable user (soft-delete)

    Tool permissions (per-user overrides)
        GET    /v1/admin/users/{user_id}/tools          list tool permission rows
        PUT    /v1/admin/users/{user_id}/tools/{name}   upsert allow/deny
        DELETE /v1/admin/users/{user_id}/tools/{name}   remove override (restore default)

    Skill permissions (per-user overrides)
        GET    /v1/admin/users/{user_id}/skills         list skill permission rows
        PUT    /v1/admin/users/{user_id}/skills/{name}  set enabled true/false
        DELETE /v1/admin/users/{user_id}/skills/{name}  remove override (restore default)

    System catalogue (read-only)
        GET    /v1/admin/tools                          all registered tools
        GET    /v1/admin/skills                         all available skills
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

from sagentclaw.api import error_json, require_user
from sagentclaw.users import admin as admin_svc
from sagentclaw.users.db import run_in_thread
from sagentclaw.users.registry import UserRecord

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _user_json(u: UserRecord) -> dict[str, Any]:
    return {
        "user_id": u.user_id,
        "display_name": u.display_name,
        "status": u.status,
        "is_admin": u.is_admin,
        "created_at": u.created_at.isoformat(),
        "updated_at": u.updated_at.isoformat(),
    }


async def _require_admin(request: web.Request) -> str:
    """Return caller's user_id or raise HTTP 401/403."""
    user_id = require_user(request)
    deps = request.app["deps"]
    record = await run_in_thread(deps.user_registry.get, user_id)
    if record is None:
        raise web.HTTPUnauthorized(
            text='{"error":{"message":"unknown user","type":"invalid_request_error","code":401}}',
            content_type="application/json",
        )
    if not record.is_admin:
        raise web.HTTPForbidden(
            text='{"error":{"message":"admin access required","type":"forbidden","code":403}}',
            content_type="application/json",
        )
    return user_id


async def _get_target_user(request: web.Request) -> UserRecord:
    """Load the ``{user_id}`` path param or raise 404."""
    target_id = request.match_info["user_id"]
    deps = request.app["deps"]
    record = await run_in_thread(deps.user_registry.get, target_id)
    if record is None:
        raise web.HTTPNotFound(
            text=f'{{"error":{{"message":"user {target_id!r} not found","type":"not_found","code":404}}}}',
            content_type="application/json",
        )
    return record


# ---------------------------------------------------------------------------
# User endpoints
# ---------------------------------------------------------------------------

async def handle_list_users(request: web.Request) -> web.Response:
    await _require_admin(request)
    deps = request.app["deps"]
    status_filter = request.rel_url.query.get("status")
    users = await run_in_thread(deps.user_registry.list_users, status=status_filter)
    return web.json_response([_user_json(u) for u in users])


async def handle_create_user(request: web.Request) -> web.Response:
    await _require_admin(request)
    deps = request.app["deps"]
    try:
        body = await request.json()
    except Exception:
        return error_json(400, "invalid JSON body")

    user_id = str(body.get("user_id") or "").strip()
    if not user_id:
        return error_json(400, "user_id is required")

    display_name = body.get("display_name")
    record = await run_in_thread(
        deps.user_registry.get_or_create, user_id, display_name=display_name
    )
    return web.json_response(_user_json(record), status=201)


async def handle_get_user(request: web.Request) -> web.Response:
    await _require_admin(request)
    record = await _get_target_user(request)
    deps = request.app["deps"]
    factory = deps.session_factory

    identities = await run_in_thread(admin_svc.list_identities, factory, record.user_id)
    sessions = await run_in_thread(admin_svc.list_sessions, factory, record.user_id)
    tool_perms = await run_in_thread(admin_svc.list_tool_permissions, factory, record.user_id)
    skill_perms = await run_in_thread(admin_svc.list_skill_permissions, factory, record.user_id)

    return web.json_response({
        **_user_json(record),
        "identities": [{"channel": c, "external_id": e} for c, e in identities],
        "sessions": sessions,
        "tool_permissions": [{"tool_name": r.tool_name, "effect": r.effect} for r in tool_perms],
        "skill_permissions": [{"skill_name": r.skill_name, "enabled": r.enabled} for r in skill_perms],
    })


async def handle_patch_user(request: web.Request) -> web.Response:
    await _require_admin(request)
    record = await _get_target_user(request)
    deps = request.app["deps"]

    try:
        body = await request.json()
    except Exception:
        return error_json(400, "invalid JSON body")

    if "status" in body:
        status = str(body["status"])
        if status not in {"active", "disabled"}:
            return error_json(400, "status must be 'active' or 'disabled'")
        try:
            record = await run_in_thread(deps.user_registry.set_status, record.user_id, status)
        except KeyError:
            raise web.HTTPNotFound()

    if "display_name" in body:
        record = await run_in_thread(
            deps.user_registry.set_display_name, record.user_id, body["display_name"]
        )

    if "is_admin" in body:
        is_admin = bool(body["is_admin"])
        record = await run_in_thread(deps.user_registry.set_admin, record.user_id, is_admin)

    return web.json_response(_user_json(record))


async def handle_disable_user(request: web.Request) -> web.Response:
    await _require_admin(request)
    record = await _get_target_user(request)
    deps = request.app["deps"]
    await run_in_thread(deps.user_registry.set_status, record.user_id, "disabled")
    return web.json_response({"disabled": True, "user_id": record.user_id})


# ---------------------------------------------------------------------------
# Tool permission endpoints
# ---------------------------------------------------------------------------

async def handle_list_tool_permissions(request: web.Request) -> web.Response:
    await _require_admin(request)
    record = await _get_target_user(request)
    deps = request.app["deps"]
    rows = await run_in_thread(admin_svc.list_tool_permissions, deps.session_factory, record.user_id)
    return web.json_response([{"tool_name": r.tool_name, "effect": r.effect} for r in rows])


async def handle_put_tool_permission(request: web.Request) -> web.Response:
    await _require_admin(request)
    record = await _get_target_user(request)
    tool_name = request.match_info["tool_name"]
    deps = request.app["deps"]

    try:
        body = await request.json()
    except Exception:
        return error_json(400, "invalid JSON body")

    effect = str(body.get("effect") or "").strip()
    if effect not in {"allow", "deny"}:
        return error_json(400, "effect must be 'allow' or 'deny'")

    def _publish(uid: str) -> None:
        deps.permissions.invalidate(uid)

    await run_in_thread(
        admin_svc.add_tool_permission,
        deps.session_factory, record.user_id, tool_name, effect,
        publish_invalidate=_publish,
    )
    return web.json_response({"user_id": record.user_id, "tool_name": tool_name, "effect": effect})


async def handle_delete_tool_permission(request: web.Request) -> web.Response:
    await _require_admin(request)
    record = await _get_target_user(request)
    tool_name = request.match_info["tool_name"]
    deps = request.app["deps"]

    def _publish(uid: str) -> None:
        deps.permissions.invalidate(uid)

    removed = await run_in_thread(
        admin_svc.remove_tool_permission,
        deps.session_factory, record.user_id, tool_name,
        publish_invalidate=_publish,
    )
    return web.json_response({"removed": removed, "tool_name": tool_name})


# ---------------------------------------------------------------------------
# Skill permission endpoints
# ---------------------------------------------------------------------------

async def handle_list_skill_permissions(request: web.Request) -> web.Response:
    await _require_admin(request)
    record = await _get_target_user(request)
    deps = request.app["deps"]
    rows = await run_in_thread(admin_svc.list_skill_permissions, deps.session_factory, record.user_id)
    return web.json_response([{"skill_name": r.skill_name, "enabled": r.enabled} for r in rows])


async def handle_put_skill_permission(request: web.Request) -> web.Response:
    await _require_admin(request)
    record = await _get_target_user(request)
    skill_name = request.match_info["skill_name"]
    deps = request.app["deps"]

    try:
        body = await request.json()
    except Exception:
        return error_json(400, "invalid JSON body")

    if "enabled" not in body:
        return error_json(400, "enabled (bool) is required")
    enabled = bool(body["enabled"])

    def _publish(uid: str) -> None:
        deps.permissions.invalidate(uid)

    await run_in_thread(
        admin_svc.set_skill_permission,
        deps.session_factory, record.user_id, skill_name, enabled,
        publish_invalidate=_publish,
    )
    return web.json_response({"user_id": record.user_id, "skill_name": skill_name, "enabled": enabled})


async def handle_delete_skill_permission(request: web.Request) -> web.Response:
    await _require_admin(request)
    record = await _get_target_user(request)
    skill_name = request.match_info["skill_name"]
    deps = request.app["deps"]

    def _publish(uid: str) -> None:
        deps.permissions.invalidate(uid)

    from sagentclaw.users.db import session_scope  # noqa: PLC0415
    from sagentclaw.users.models import SkillPermission  # noqa: PLC0415

    def _remove() -> bool:
        with session_scope(deps.session_factory) as s:
            row = s.get(SkillPermission, (record.user_id, skill_name))
            if row is None:
                return False
            s.delete(row)
        _publish(record.user_id)
        return True

    removed = await run_in_thread(_remove)
    return web.json_response({"removed": removed, "skill_name": skill_name})


# ---------------------------------------------------------------------------
# System catalogue endpoints
# ---------------------------------------------------------------------------

async def handle_list_all_tools(request: web.Request) -> web.Response:
    await _require_admin(request)
    deps = request.app["deps"]
    defs = deps.tool_registry.schemas_all()
    tools = []
    for d in defs:
        fn = d.get("function") or d
        tools.append({
            "name": fn.get("name", ""),
            "description": fn.get("description", ""),
        })
    return web.json_response(tools)


async def handle_list_all_skills(request: web.Request) -> web.Response:
    await _require_admin(request)
    deps = request.app["deps"]
    if deps.skills is None:
        return web.json_response([])
    skills = await run_in_thread(deps.skills.all_skills)
    return web.json_response([
        {"name": s.name, "description": s.description}
        for s in skills
    ])


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------

def register_routes(app: web.Application) -> None:
    app.router.add_get("/v1/admin/users", handle_list_users)
    app.router.add_post("/v1/admin/users", handle_create_user)
    app.router.add_get("/v1/admin/users/{user_id}", handle_get_user)
    app.router.add_patch("/v1/admin/users/{user_id}", handle_patch_user)
    app.router.add_delete("/v1/admin/users/{user_id}", handle_disable_user)

    app.router.add_get("/v1/admin/users/{user_id}/tools", handle_list_tool_permissions)
    app.router.add_put("/v1/admin/users/{user_id}/tools/{tool_name}", handle_put_tool_permission)
    app.router.add_delete("/v1/admin/users/{user_id}/tools/{tool_name}", handle_delete_tool_permission)

    app.router.add_get("/v1/admin/users/{user_id}/skills", handle_list_skill_permissions)
    app.router.add_put("/v1/admin/users/{user_id}/skills/{skill_name}", handle_put_skill_permission)
    app.router.add_delete("/v1/admin/users/{user_id}/skills/{skill_name}", handle_delete_skill_permission)

    app.router.add_get("/v1/admin/tools", handle_list_all_tools)
    app.router.add_get("/v1/admin/skills", handle_list_all_skills)
