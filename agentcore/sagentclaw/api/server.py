"""OpenAI-compatible HTTP API server.

Endpoints:
- POST /v1/chat/completions  — chat (streaming + non-streaming)
- GET  /v1/models            — list models
- GET  /v1/sessions          — list user sessions
- GET  /v1/sessions/{id}     — session detail
- DELETE /v1/sessions/{id}   — delete session
- GET  /v1/me               — user profile + tools + skills
- GET  /health              — liveness probe
"""

from __future__ import annotations

import asyncio
import json as _json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from aiohttp import web
from loguru import logger

from sagentclaw.agent.runner import RunnerDeps, SessionRunner
from sagentclaw.agent.skills import SkillsLoader, builtin_skills_dir
from sagentclaw.api import APIDeps, error_json, get_session_lock, require_user
from sagentclaw.bus.envelope import Envelope
from sagentclaw.session.store import SessionRecord, SessionStore
from sagentclaw.users import admin as admin_ops
from sagentclaw.workspace.resolver import (
    make_session_key,
    parse_session_key,
)

API_CHANNEL = "api"
DEFAULT_SESSION_ID = "default"


@dataclass(slots=True)
class _RunningChat:
    task: asyncio.Task[Any]
    user_id: str
    session_key: str
    started_at: float


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _deps(app: web.Application) -> APIDeps:
    return app["deps"]


def _chat_completion_response(content: str, model: str) -> dict[str, Any]:
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


def _sse_chunk(delta: str, model: str, chunk_id: str, finish_reason: str | None = None) -> bytes:
    payload = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": {"content": delta} if delta else {},
                "finish_reason": finish_reason,
            }
        ],
    }
    return f"data: {_json.dumps(payload, ensure_ascii=False)}\n\n".encode()


def _sse_tool_event(event: dict[str, Any]) -> bytes:
    payload: dict[str, Any] = {
        "phase": event.get("phase") or event.get("status") or "",
        "name": event.get("name") or "",
        "call_id": event.get("call_id") or "",
    }
    if event.get("arguments"):
        payload["arguments"] = event["arguments"]
    if event.get("error"):
        payload["error"] = str(event["error"])[:200]
    elif event.get("reason"):
        payload["error"] = str(event["reason"])[:200]
    return f"event: tool_call\ndata: {_json.dumps(payload, ensure_ascii=False)}\n\n".encode()


_SSE_DONE = b"data: [DONE]\n\n"


def _extract_text_from_messages(
    body: dict[str, Any],
) -> tuple[str, str | None, list[dict[str, str]], list[dict[str, Any]]]:
    """Extract current user text, session_id, system messages, and request history.

    ``system`` messages are kept separate so SessionRunner can pass them
    through as supported system-role messages instead of folding them into user
    text. Non-system messages before the last user message are preserved as
    request history for OpenAI-compatible callers that send full ``messages``.
    """
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return "", None, [], []

    session_id = body.get("session_id")

    def _content_to_str(content: Any) -> str:
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            parts = [
                block.get("text", "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            return " ".join(parts).strip()
        return str(content).strip()

    system_messages: list[dict[str, str]] = []
    last_user: dict | None = None
    last_user_index = -1

    for index, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "system":
            text = _content_to_str(msg.get("content", ""))
            if text:
                system_messages.append({"role": "system", "content": text})
        elif role == "user":
            last_user = msg
            last_user_index = index

    if last_user is None:
        return "", session_id, [], []

    user_text = _content_to_str(last_user.get("content", ""))
    request_history: list[dict[str, Any]] = []
    for msg in messages[:last_user_index]:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role not in ("user", "assistant", "tool"):
            continue
        content = _content_to_str(msg.get("content", ""))
        clean: dict[str, Any] = {"role": role, "content": content}
        if role == "assistant" and msg.get("tool_calls"):
            clean["tool_calls"] = msg["tool_calls"]
        if role == "tool" and msg.get("tool_call_id"):
            clean["tool_call_id"] = msg["tool_call_id"]
        if role == "tool" and msg.get("name"):
            clean["name"] = msg["name"]
        request_history.append(clean)

    return user_text, session_id, system_messages, request_history


async def _dispatch_chat(
    app: web.Application,
    user_id: str,
    text: str,
    session_id: str,
    progress_callback: Any | None = None,
    tool_event_callback: Any | None = None,
    system_prompt: str | None = None,
    system_messages: list[dict[str, str]] | None = None,
    request_history: list[dict[str, Any]] | None = None,
) -> Any:
    """Run SessionRunner for one turn."""
    deps = _deps(app)
    session_key = make_session_key(API_CHANNEL, user_id, session_id)

    # Set CronTool session context so add_job knows which channel/user to deliver to.
    cron_tool = app.get("cron_tool")
    if cron_tool is not None:
        cron_tool.set_context(
            channel=API_CHANNEL,
            chat_id=user_id,
            session_key=session_key,
        )

    lock = get_session_lock(app, session_key)
    async with lock:
        runner = SessionRunner(RunnerDeps(
            provider=deps.provider,
            model=deps.model,
            tool_registry=deps.tool_registry,
            workspace_resolver=deps.workspace_resolver,
            session_factory=deps.session_factory,
            settings=deps.settings,
            audit=deps.audit,
            skills=deps.skills,
            event_bus=deps.event_bus,
        ))
        env = Envelope(
            session_key=session_key,
            channel=API_CHANNEL,
            user_id=user_id,
            payload={"text": text},
        )
        return await runner.dispatch(
            env,
            progress_callback=progress_callback,
            tool_event_callback=tool_event_callback,
            system_prompt=system_prompt,
            system_messages=system_messages,
            request_history=request_history,
        )


async def _dispatch_registered_chat(
    app: web.Application,
    user_id: str,
    text: str,
    session_id: str,
    progress_callback: Any | None = None,
    tool_event_callback: Any | None = None,
    system_prompt: str | None = None,
    system_messages: list[dict[str, str]] | None = None,
    request_history: list[dict[str, Any]] | None = None,
) -> Any:
    """Run a chat turn and expose its asyncio task for cancellation."""
    session_key = make_session_key(API_CHANNEL, user_id, session_id)
    task = asyncio.create_task(
        _dispatch_chat(
            app,
            user_id,
            text,
            session_id,
            progress_callback=progress_callback,
            tool_event_callback=tool_event_callback,
            system_prompt=system_prompt,
            system_messages=system_messages,
            request_history=request_history,
        ),
        name=f"api-chat-{user_id}-{session_id}",
    )
    running: dict[str, dict[asyncio.Task[Any], _RunningChat]] = app["running_chats"]
    bucket = running.setdefault(session_key, {})
    bucket[task] = _RunningChat(
        task=task,
        user_id=user_id,
        session_key=session_key,
        started_at=time.monotonic(),
    )
    try:
        return await task
    finally:
        bucket.pop(task, None)
        if not bucket:
            running.pop(session_key, None)


def _save_cancelled_chat(
    app: web.Application,
    user_id: str,
    session_id: str,
    *,
    user_content: str = "",
    assistant_content: str = "",
) -> bool:
    """Mark a cancelled API turn so refresh/history shows the stopped state."""

    deps = _deps(app)
    deps.user_registry.get_or_create(user_id)
    workspace = deps.workspace_resolver.resolve(API_CHANNEL, user_id)
    store = SessionStore(
        workspace,
        channel=API_CHANNEL,
        user_id=user_id,
        session_factory=deps.session_factory,
    )
    record = store.load(session_id)
    if record is None:
        if not user_content and not assistant_content:
            return False
        record = SessionRecord(
            session_id=session_id,
            user_id=user_id,
            channel=API_CHANNEL,
        )

    if user_content:
        last_user = next(
            (m for m in reversed(record.messages) if m.get("role") == "user"),
            None,
        )
        if last_user is None or last_user.get("content") != user_content:
            record.messages.append({"role": "user", "content": user_content})

    last_assistant = next(
        (m for m in reversed(record.messages) if m.get("role") == "assistant"),
        None,
    )
    if last_assistant is not None:
        if assistant_content:
            last_assistant["content"] = assistant_content
        last_assistant["stopped"] = True
    else:
        record.messages.append({
            "role": "assistant",
            "content": assistant_content,
            "stopped": True,
        })

    record.metadata["stopped"] = True
    store.save(record)
    return True


def _cancel_running_chat(
    app: web.Application,
    user_id: str,
    session_id: str,
    *,
    user_content: str = "",
    assistant_content: str = "",
) -> dict[str, Any]:
    session_key = make_session_key(API_CHANNEL, user_id, session_id)
    running: dict[str, dict[asyncio.Task[Any], _RunningChat]] = app["running_chats"]
    chat_tasks_cancelled = 0

    for task in list(running.get(session_key, {})):
        if task.done():
            continue
        task.cancel()
        chat_tasks_cancelled += 1

    subagents_cancelled = 0
    subagent_manager = app.get("subagent_manager")
    cancel_for_session = getattr(subagent_manager, "cancel_for_session", None)
    if callable(cancel_for_session):
        subagents_cancelled = int(cancel_for_session(session_key) or 0)

    stopped_marked = False
    try:
        stopped_marked = _save_cancelled_chat(
            app,
            user_id,
            session_id,
            user_content=user_content,
            assistant_content=assistant_content,
        )
    except Exception:
        logger.exception("failed to persist cancelled chat for {}", session_key)

    total = chat_tasks_cancelled + subagents_cancelled
    return {
        "cancelled": total > 0 or stopped_marked,
        "stopped": stopped_marked,
        "session_id": session_id,
        "session_key": session_key,
        "chat_tasks_cancelled": chat_tasks_cancelled,
        "subagents_cancelled": subagents_cancelled,
    }


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


async def handle_health(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


async def handle_models(request: web.Request) -> web.Response:
    model_name = request.app["model_name"]
    return web.json_response({
        "object": "list",
        "data": [
            {
                "id": model_name,
                "object": "model",
                "created": 0,
                "owned_by": "sagentclaw",
            }
        ],
    })


async def handle_me(request: web.Request) -> web.Response:
    user_id = require_user(request)
    deps = _deps(request.app)

    record = deps.user_registry.get(user_id)
    if record is None:
        return error_json(404, "unknown user")
    if record.status != "active":
        return error_json(403, "user disabled")

    tools = [
        s["function"]["name"]
        for s in deps.tool_registry.schemas_for_user(user_id)
    ]
    skill_names: list[str] = []
    if deps.skills is not None or deps.workspace_resolver is not None:
        workspace = deps.workspace_resolver.resolve(API_CHANNEL, user_id)
        base = deps.skills
        scoped_skills = SkillsLoader(
            workspace=workspace,
            builtin_dir=(base._builtin_dir if base is not None else None) or builtin_skills_dir(),
            policy=base._policy if base is not None else None,
        )
        skill_names = sorted(s.name for s in scoped_skills.enabled_for_user(user_id))

    return web.json_response({
        "user_id": record.user_id,
        "display_name": record.display_name,
        "status": record.status,
        "is_admin": record.is_admin,
        "tools": tools,
        "skills": skill_names,
    })


async def handle_chat_completions(request: web.Request) -> web.Response:
    user_id = require_user(request)
    deps = _deps(request.app)

    record = deps.user_registry.get(user_id)
    if record is None:
        # Auto-register if enabled
        deps.user_registry.get_or_create(user_id)
    elif record.status != "active":
        return error_json(403, "user disabled")

    try:
        body = await request.json()
    except Exception:
        return error_json(400, "invalid JSON body")

    # Support x-openclaw-session-key header as direct session_id
    openclaw_key = request.headers.get("x-openclaw-session-key", "").strip()
    if openclaw_key:
        text, _, system_messages, request_history = _extract_text_from_messages(body)
        session_id = openclaw_key
    else:
        text, session_id, system_messages, request_history = _extract_text_from_messages(body)
        session_id = session_id or DEFAULT_SESSION_ID
    system_messages_arg = system_messages or None
    request_history_arg = request_history or None
    stream = body.get("stream", False)

    if not text:
        return error_json(400, "empty message")

    model_name = body.get("model") or request.app["model_name"]
    timeout = request.app["request_timeout"]

    if stream:
        return await _handle_stream(
            request,
            user_id,
            text,
            session_id,
            model_name,
            timeout,
            system_messages=system_messages_arg,
            request_history=request_history_arg,
        )

    try:
        result = await asyncio.wait_for(
            _dispatch_registered_chat(
                request.app,
                user_id,
                text,
                session_id,
                system_messages=system_messages_arg,
                request_history=request_history_arg,
            ),
            timeout=timeout,
        )
    except asyncio.CancelledError:
        return error_json(499, "request cancelled", "cancelled")
    except asyncio.TimeoutError:
        return error_json(504, "request timed out")
    except Exception:
        logger.exception("chat dispatch failed for {}", user_id)
        return error_json(500, "internal server error", "server_error")

    content = result.final_content or ""
    return web.json_response(_chat_completion_response(content, model_name))


async def _handle_stream(
    request: web.Request,
    user_id: str,
    text: str,
    session_id: str,
    model_name: str,
    timeout: float,
    system_prompt: str | None = None,
    system_messages: list[dict[str, str]] | None = None,
    request_history: list[dict[str, Any]] | None = None,
) -> web.StreamResponse:
    resp = web.StreamResponse(
        status=200,
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
    await resp.prepare(request)

    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    async def _safe_write(data: bytes) -> None:
        try:
            await resp.write(data)
        except (ConnectionResetError, RuntimeError, BrokenPipeError) as exc:
            logger.info(
                "stream client disconnected for {} session_id={}: {}",
                user_id,
                session_id,
                exc,
            )
            raise asyncio.CancelledError() from exc

    async def _best_effort_write(data: bytes) -> None:
        try:
            await resp.write(data)
        except (ConnectionResetError, RuntimeError, BrokenPipeError):
            pass

    async def _on_delta(delta: str) -> None:
        if delta:
            await _safe_write(_sse_chunk(delta, model_name, chunk_id))

    async def _on_tool_event(event: dict[str, Any]) -> None:
        await _safe_write(_sse_tool_event(event))

    _SSE_HEARTBEAT = b": heartbeat\n\n"
    _HEARTBEAT_INTERVAL = 15.0

    async def _heartbeat() -> None:
        while True:
            await asyncio.sleep(_HEARTBEAT_INTERVAL)
            await _best_effort_write(_SSE_HEARTBEAT)

    heartbeat_task = asyncio.create_task(_heartbeat())
    try:
        await asyncio.wait_for(
            _dispatch_registered_chat(
                request.app, user_id, text, session_id,
                progress_callback=_on_delta,
                tool_event_callback=_on_tool_event,
                system_prompt=system_prompt,
                system_messages=system_messages,
                request_history=request_history,
            ),
            timeout=timeout,
        )
    except asyncio.CancelledError:
        await _best_effort_write(_sse_chunk("", model_name, chunk_id, finish_reason="stop"))
        await _best_effort_write(_SSE_DONE)
        return resp
    except asyncio.TimeoutError:
        err = _json.dumps({"error": {"message": "request timed out", "type": "server_error", "code": 504}})
        await _best_effort_write(f"data: {err}\n\n".encode())
        await _best_effort_write(_SSE_DONE)
        return resp
    except Exception:
        logger.exception("streaming chat failed for {}", user_id)
        err = _json.dumps({"error": {"message": "internal server error", "type": "server_error", "code": 500}})
        await _best_effort_write(f"data: {err}\n\n".encode())
        await _best_effort_write(_SSE_DONE)
        return resp
    finally:
        heartbeat_task.cancel()

    await _best_effort_write(_sse_chunk("", model_name, chunk_id, finish_reason="stop"))
    await _best_effort_write(_SSE_DONE)
    return resp


async def handle_cancel_chat_completion(request: web.Request) -> web.Response:
    user_id = require_user(request)

    try:
        body = await request.json()
    except Exception:
        body = {}

    session_id = str(
        body.get("session_id")
        or request.query.get("session_id")
        or DEFAULT_SESSION_ID
    ).strip()
    if not session_id:
        return error_json(400, "session_id is required")
    if session_id.startswith(f"{API_CHANNEL}:"):
        try:
            channel, owner_id, raw_session_id = parse_session_key(session_id)
        except ValueError:
            return error_json(400, "invalid session_id")
        if channel != API_CHANNEL or owner_id != user_id:
            return error_json(403, "permission denied")
        session_id = raw_session_id

    return web.json_response(_cancel_running_chat(
        request.app,
        user_id,
        session_id,
        user_content=str(body.get("user_content") or ""),
        assistant_content=str(body.get("assistant_content") or ""),
    ))


async def handle_list_sessions(request: web.Request) -> web.Response:
    user_id = require_user(request)
    deps = _deps(request.app)

    by_session_key: dict[str, dict[str, Any]] = {}
    workspace = deps.workspace_resolver.resolve(API_CHANNEL, user_id)
    store = SessionStore(
        workspace,
        channel=API_CHANNEL,
        user_id=user_id,
        session_factory=deps.session_factory,
    )

    rows = admin_ops.list_sessions(deps.session_factory, user_id)
    for row in rows:
        # Only show active sessions from the api channel
        if row.get("channel") != API_CHANNEL:
            continue
        if row.get("status") == "archived":
            continue
        session_key = row.get("session_key", "")
        try:
            _, _, session_id = parse_session_key(session_key)
        except ValueError:
            continue
        record = store.load(session_id)
        if record is None or record.status == "archived":
            continue
        by_session_key[session_key] = {
            "id": session_id,
            "session_key": session_key,
            "created_at": record.created_at.isoformat(),
            "updated_at": record.last_active.isoformat(),
            "title": record.title,
            "status": record.status,
        }

    # session_index is a cache. Scan session files too so cancelled turns
    # remain visible even if the index write was missed or delayed.
    for session_id in store.list_ids():
        record = store.load(session_id)
        if record is None or record.status == "archived":
            continue
        session_key = record.session_key
        by_session_key[session_key] = {
            "id": session_id,
            "session_key": session_key,
            "created_at": record.created_at.isoformat(),
            "updated_at": record.last_active.isoformat(),
            "title": record.title,
            "status": record.status,
        }

    data = sorted(
        by_session_key.values(),
        key=lambda item: str(item.get("updated_at") or ""),
        reverse=True,
    )
    return web.json_response({"object": "list", "data": data})


async def handle_get_session(request: web.Request) -> web.Response:
    user_id = require_user(request)
    session_id = request.match_info["session_id"]
    deps = _deps(request.app)

    record, _ = _load_api_session(deps, user_id, session_id)
    if record is None:
        return error_json(404, f"session '{session_id}' not found")

    messages = []
    for msg in record.messages:
        role = msg.get("role", "")
        content = msg.get("content", "")
        if role in ("user", "assistant"):
            messages.append({
                "role": role,
                "content": content if isinstance(content, str) else str(content),
                "stopped": bool(msg.get("stopped")) if role == "assistant" else False,
            })

    return web.json_response({
        "id": record.session_id,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.last_active.isoformat(),
        "title": record.title,
        "messages": messages,
    })


async def handle_delete_session(request: web.Request) -> web.Response:
    user_id = require_user(request)
    session_id = request.match_info["session_id"]
    deps = _deps(request.app)

    record, store = _load_api_session(deps, user_id, session_id)
    if record is None or store is None:
        return error_json(404, f"session '{session_id}' not found")

    store.delete(session_id)
    return web.json_response({"deleted": True, "id": session_id})


async def handle_orchestrator_events(request: web.Request) -> web.StreamResponse:
    """SSE endpoint: real-time orchestrator events for a session."""
    user_id = require_user(request)
    session_id = request.match_info["session_id"]
    deps = _deps(request.app)

    # Only verify user auth — the session may not exist yet on the server
    # when the frontend connects (it gets created on first chat message).
    # EventBus is session-keyed and will deliver events once available.
    user_record = deps.user_registry.get(user_id)
    if user_record is None or user_record.status != "active":
        return error_json(403, "user not active")

    event_bus = request.app.get("event_bus")
    if event_bus is None:
        return error_json(501, "event bus not available")

    resp = web.StreamResponse(
        status=200,
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
    await resp.prepare(request)

    queue = await event_bus.subscribe(session_id)
    try:
        while True:
            event = await queue.get()
            payload = _json.dumps(event.data, ensure_ascii=False)
            line = f"event: {event.type}\ndata: {payload}\n\n"
            try:
                await resp.write(line.encode())
            except (ConnectionResetError, RuntimeError, BrokenPipeError):
                break
    except asyncio.CancelledError:
        pass
    finally:
        await event_bus.unsubscribe(session_id, queue)

    return resp


async def handle_orchestrator_state(request: web.Request) -> web.Response:
    """Return current orchestrator state snapshot for a session."""
    user_id = require_user(request)
    session_id = request.match_info["session_id"]
    deps = _deps(request.app)

    record, _ = _load_api_session(deps, user_id, session_id)
    if record is None:
        return error_json(404, f"session '{session_id}' not found")

    metadata = record.metadata or {}
    orch_state = metadata.get("orchestrator_state")
    task_tree = metadata.get("orchestrator_task_tree")

    return web.json_response({
        "orchestrator_state": orch_state,
        "task_tree": task_tree,
    })


# ---------------------------------------------------------------------------
# Session helpers
# ---------------------------------------------------------------------------


def _load_api_session(deps: APIDeps, user_id: str, session_id: str):
    """Load a session record owned by ``user_id`` on the ``api`` channel."""
    workspace = deps.workspace_resolver.resolve(API_CHANNEL, user_id)
    store = SessionStore(
        workspace,
        channel=API_CHANNEL,
        user_id=user_id,
        session_factory=deps.session_factory,
    )
    record = store.load(session_id)
    if record is None:
        return None, None
    return record, store


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_routes(app: web.Application) -> None:
    app.router.add_get("/health", handle_health)
    app.router.add_get("/v1/models", handle_models)
    app.router.add_get("/v1/me", handle_me)
    app.router.add_post("/v1/chat/completions", handle_chat_completions)
    app.router.add_post("/v1/chat/completions/cancel", handle_cancel_chat_completion)
    app.router.add_get("/v1/sessions", handle_list_sessions)
    app.router.add_get("/v1/sessions/{session_id}", handle_get_session)
    app.router.add_delete("/v1/sessions/{session_id}", handle_delete_session)
    app.router.add_get("/v1/sessions/{session_id}/orchestrator/events", handle_orchestrator_events)
    app.router.add_get("/v1/sessions/{session_id}/orchestrator/state", handle_orchestrator_state)
