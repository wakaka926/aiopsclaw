# SAgentClaw HTTP API

OpenAI-compatible HTTP API server. Launched via `python -m sagentclaw serve`.

---

## Base URL

Default: `http://{api.host}:{api.port}` from `config.json` (e.g. `http://192.168.3.191:8901`).

## Authentication

All `/v1/*` endpoints require:

```
Authorization: Bearer <user_id>
```

The token is treated as the user_id directly. In production, wire a real auth layer upstream that resolves tokens to user_ids.

## Error format

```json
{"error": {"message": "...", "type": "invalid_request_error", "code": 400}}
```

---

## Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/health` | Liveness probe |
| GET | `/v1/models` | List available models |
| GET | `/v1/me` | User profile + tools + skills |
| POST | `/v1/chat/completions` | Chat (streaming + non-streaming) |
| GET | `/v1/sessions` | List user sessions |
| GET | `/v1/sessions/{id}` | Session detail + messages |
| DELETE | `/v1/sessions/{id}` | Delete session |
| GET | `/v1/sessions/{id}/orchestrator/events` | 实时 orchestrator 事件（SSE） |
| GET | `/v1/sessions/{id}/orchestrator/state` | orchestrator 状态快照 |
| GET | `/v1/files/list` | List directory |
| GET | `/v1/files/stat` | Stat file/dir |
| GET | `/v1/files/read` | Read file content |
| PUT | `/v1/files/write` | Write file |
| GET | `/v1/files/download` | Stream download |
| POST | `/v1/files/upload` | Upload files |
| POST | `/v1/files/mkdir` | Create directory |
| POST | `/v1/files/rename` | Rename/move |
| DELETE | `/v1/files/delete` | Delete file/dir |
| POST | `/v1/files/copy` | Copy file/dir |

---

## GET /health

```json
{"status": "ok"}
```

No auth required.

---

## GET /v1/models

```json
{
  "object": "list",
  "data": [{"id": "qwen36", "object": "model", "created": 0, "owned_by": "sagentclaw"}]
}
```

---

## GET /v1/me

```
Authorization: Bearer alice
```

```json
{
  "user_id": "alice",
  "display_name": "Alice",
  "status": "active",
  "tools": ["ask_user", "edit_file", "exec", "glob", "grep", "list_dir", "read_file", "web_fetch", "web_search", "write_file"],
  "skills": ["cron", "memory", "weather"]
}
```

---

## POST /v1/chat/completions

OpenAI-compatible chat endpoint.

**Request:**

```json
{
  "messages": [{"role": "user", "content": "hello"}],
  "stream": false,
  "model": "qwen36",
  "session_id": "optional-session-id"
}
```

- `messages`: Only the last user message is extracted and sent to the agent loop.
- `stream`: Set `true` for SSE streaming.
- `session_id`: Optional. Defaults to `"default"`. Reuse across turns for persistent multi-turn context.
- `model`: Optional override.

Alternatively, pass the header `x-openclaw-session-key: <session_key>` to address a session directly by its full key (e.g. `api:alice:my-session`). This takes precedence over `session_id` in the body.

**Response (non-streaming):**

```json
{
  "id": "chatcmpl-abc123",
  "object": "chat.completion",
  "created": 1715731200,
  "model": "qwen36",
  "choices": [{
    "index": 0,
    "message": {"role": "assistant", "content": "Hello!"},
    "finish_reason": "stop"
  }],
  "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
}
```

**Streaming (stream: true):**

Response type: `text/event-stream`

```
event: tool_call
data: {"phase": "ok", "name": "read_file", "call_id": "t1"}

data: {"id":"chatcmpl-abc","object":"chat.completion.chunk","created":1715731200,"model":"qwen36","choices":[{"index":0,"delta":{"content":"Hello!"},"finish_reason":null}]}

data: {"id":"chatcmpl-abc","object":"chat.completion.chunk","created":1715731200,"model":"qwen36","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}

data: [DONE]
```

---

## GET /v1/sessions

Only sessions on the `api` channel with status `active` are returned.

```json
{
  "object": "list",
  "data": [
    {
      "id": "s1",
      "session_key": "api:alice:s1",
      "created_at": "2026-05-10T09:12:30+00:00",
      "updated_at": "2026-05-12T16:04:55+00:00",
      "title": "first chat",
      "status": "active"
    }
  ]
}
```

---

## GET /v1/sessions/{session_id}

```json
{
  "id": "s1",
  "created_at": "2026-05-10T09:12:30+00:00",
  "updated_at": "2026-05-12T16:04:55+00:00",
  "title": "first chat",
  "messages": [
    {"role": "user", "content": "hi"},
    {"role": "assistant", "content": "hello"}
  ]
}
```

Only user/assistant messages are returned (tool scaffolding stripped).

---

## DELETE /v1/sessions/{session_id}

```json
{"deleted": true, "id": "s1"}
```

---

## GET /v1/files/list

```
GET /v1/files/list?path=.&hidden=0
```

```json
{
  "path": ".",
  "items": [
    {"id": "base64-path", "name": "notes.txt", "path": "notes.txt", "type": "file", "size": 42, "mtime": 1715731200, "is_symlink": false},
    {"id": "base64-path", "name": "memory", "path": "memory", "type": "folder", "size": 4096, "mtime": 1715731200, "is_symlink": false}
  ]
}
```

---

## GET /v1/files/stat

```
GET /v1/files/stat?path=notes.txt
```

Returns a single entry object (same shape as items in `/list`).

---

## GET /v1/files/read

```
GET /v1/files/read?path=notes.txt
```

```json
{"path": "notes.txt", "content": "file text here", "encoding": "utf-8", "size": 14}
```

Binary files return `"encoding": "base64"` with base64-encoded content.
Files > 50MB rejected (use `/download` instead).

---

## PUT /v1/files/write

```json
{"path": "notes.txt", "content": "new content", "encoding": "utf-8"}
```

Returns the entry dict for the written file. Supports `"encoding": "base64"` for binary.

---

## GET /v1/files/download

```
GET /v1/files/download?path=image.png
```

Streaming binary response with `Content-Disposition: attachment`.

---

## POST /v1/files/upload

Multipart form:
- `path`: target directory (optional, defaults to workspace root)
- `file` / `files` / `files[]`: binary file(s)

```json
{"uploaded": [{entry}, {entry}]}
```

---

## POST /v1/files/mkdir

```json
{"path": "subdir/new"}
```

Returns entry dict for created directory.

---

## POST /v1/files/rename

```json
{"src": "old.txt", "dst": "new.txt"}
```
or
```json
{"path": "old.txt", "newName": "new.txt"}
```

```json
{"src": "old.txt", "dst": "new.txt", "entry": {...}}
```

---

## DELETE /v1/files/delete

```
DELETE /v1/files/delete?path=old.txt&recursive=0
```

```json
{"deleted": true, "path": "old.txt"}
```

Non-empty directories require `recursive=1`.

---

## POST /v1/files/copy

```json
{"src": "a.txt", "dst": "b.txt"}
```

```json
{"src": "a.txt", "dst": "b.txt", "entry": {...}}
```

---

## Running

```bash
# Start API server
python -m sagentclaw serve -c config.json

# Override host/port
python -m sagentclaw serve -c config.json --host 0.0.0.0 --port 9000

# Test
curl http://192.168.3.191:8901/health
curl -H "Authorization: Bearer alice" http://192.168.3.191:8901/v1/me
curl -X POST -H "Authorization: Bearer alice" -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"hello"}]}' \
  http://192.168.3.191:8901/v1/chat/completions
```

---

## GET /v1/sessions/{session_id}/orchestrator/events

实时 SSE 流，推送 orchestrator 事件。前端连接后持续接收，直到会话结束或断开。

**事件类型：**

| type | 说明 |
|------|------|
| `task_tree_updated` | 任务树快照更新（节点状态变化时推送） |
| `subagent_status` | 单个子代理状态变化（running / completed / error / cancelled） |
| `conflict_detected` | 冲突仲裁结果 |
| `human_gate` | 需要人工介入 |
| `human_gate_resolved` | 人工介入已处理 |
| `orchestrator_completed` | 所有子任务完成，包含最终摘要 |

**task_tree_updated data 结构：**

```json
{
  "nodes": [
    {
      "id": "sub-abc123",
      "instruction": "分析技术可行性",
      "node_type": "auto_task",
      "status": "done",
      "depends_on": [],
      "soft_depends_on": [],
      "assigned_to": "sub-abc123",
      "result_summary": "技术可行，建议采用方案A",
      "error": null,
      "priority": 0,
      "estimated_cost": 1
    }
  ],
  "updated_node_id": "sub-abc123"
}
```

**status 取值：** `pending` / `in_progress` / `done` / `failed` / `cancelled`

**subagent_status data 结构：**

```json
{
  "agent_id": "sub-abc123",
  "name": "分析技术可行性",
  "status": "completed",
  "error": null
}
```

**orchestrator_completed data 结构：**

```json
{
  "task_id": "orch-001",
  "goal": "从三个维度分析方案",
  "summary": "技术可行，成本适中，时间周期约3个月",
  "node_count": 3
}
```

**SSE 格式：**

```
event: task_tree_updated
data: {"nodes": [...], "updated_node_id": "sub-abc123"}

event: subagent_status
data: {"agent_id": "sub-abc123", "name": "...", "status": "completed"}

event: orchestrator_completed
data: {"task_id": "...", "summary": "...", "node_count": 3}
```

---

## GET /v1/sessions/{session_id}/orchestrator/state

返回当前 orchestrator 状态快照（从 session metadata 读取，不需要 SSE 连接）。

```json
{
  "orchestrator_state": {
    "task_id": "orch-001",
    "goal": "从三个维度分析方案",
    "understanding": {
      "facts": [{"content": "技术可行", "source": "sub-abc123", "confidence": "high"}],
      "hypotheses": [],
      "conflicts": [],
      "open_questions": [],
      "summary": "技术可行，成本适中"
    }
  },
  "task_tree": {
    "tasks": {
      "sub-abc123": {"id": "sub-abc123", "instruction": "...", "status": "done", ...}
    }
  }
}
```

`orchestrator_state` 和 `task_tree` 在会话未运行过 orchestrator 时为 `null`。
