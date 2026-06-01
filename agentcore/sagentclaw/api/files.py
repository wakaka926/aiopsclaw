"""Workspace file management API.

Endpoints:
- GET    /v1/files/list?path=&hidden=0    — list directory
- GET    /v1/files/stat?path=             — stat single entry
- GET    /v1/files/read?path=             — read file (text/base64)
- PUT    /v1/files/write                  — write file
- GET    /v1/files/download?path=         — streaming download
- POST   /v1/files/upload                 — multipart upload
- POST   /v1/files/mkdir                  — create directory
- POST   /v1/files/rename                 — rename/move
- DELETE /v1/files/delete?path=&recursive=0 — delete
- POST   /v1/files/copy                   — copy file/dir
"""

from __future__ import annotations

import base64
import mimetypes
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from aiohttp import web

from sagentclaw.api import APIDeps, error_json, require_user

MAX_FILE_SIZE = 50 * 1024 * 1024  # kept for backwards compat; prefer app config
DOWNLOAD_CHUNK_SIZE = 64 * 1024


def _get_max_file_size(request: web.Request) -> int:
    from sagentclaw.api import APIConfig
    cfg: APIConfig = request.app.get("config") or APIConfig()
    return cfg.max_file_size_bytes


# ---------------------------------------------------------------------------
# Path safety
# ---------------------------------------------------------------------------


def _safe_resolve(user_root: Path, rel_path: str) -> Path:
    """Resolve a relative path safely within user_root.

    Rejects:
    - Absolute paths
    - NUL bytes
    - .. traversal that escapes root
    - Symlinks that point outside root
    """
    if "\x00" in rel_path:
        raise ValueError("path contains NUL byte")
    if os.path.isabs(rel_path):
        raise ValueError("absolute paths not allowed")

    candidate = (user_root / rel_path).resolve()
    root_resolved = user_root.resolve()

    try:
        candidate.relative_to(root_resolved)
    except ValueError:
        raise ValueError("path escapes workspace root")

    return candidate


def _entry(user_root: Path, path: Path) -> dict[str, Any]:
    """Build a file/directory entry dict."""
    try:
        stat = path.lstat()
    except OSError:
        stat = None

    rel = path.relative_to(user_root.resolve())
    return {
        "id": base64.urlsafe_b64encode(str(rel).encode()).decode(),
        "name": path.name,
        "path": str(rel),
        "type": "folder" if path.is_dir() else "file",
        "size": stat.st_size if stat else 0,
        "mtime": int(stat.st_mtime) if stat else 0,
        "is_symlink": path.is_symlink(),
    }


def _get_workspace(request: web.Request, user_id: str) -> Path:
    deps: APIDeps = request.app["deps"]
    return deps.workspace_resolver.resolve("api", user_id)


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


async def handle_list(request: web.Request) -> web.Response:
    user_id = require_user(request)
    user_root = _get_workspace(request, user_id)
    rel_path = request.query.get("path", ".")
    show_hidden = request.query.get("hidden", "0") == "1"

    try:
        target = _safe_resolve(user_root, rel_path)
    except ValueError as e:
        return error_json(400, str(e))

    if not target.exists():
        return error_json(404, f"path not found: {rel_path}")
    if not target.is_dir():
        return error_json(400, f"not a directory: {rel_path}")

    items = []
    for child in sorted(target.iterdir()):
        if not show_hidden and child.name.startswith("."):
            continue
        items.append(_entry(user_root, child))

    rel = target.relative_to(user_root.resolve())
    return web.json_response({"path": str(rel), "items": items})


async def handle_stat(request: web.Request) -> web.Response:
    user_id = require_user(request)
    user_root = _get_workspace(request, user_id)
    rel_path = request.query.get("path", "")

    if not rel_path:
        return error_json(400, "path parameter required")

    try:
        target = _safe_resolve(user_root, rel_path)
    except ValueError as e:
        return error_json(400, str(e))

    if not target.exists():
        return error_json(404, f"not found: {rel_path}")

    return web.json_response(_entry(user_root, target))


async def handle_read(request: web.Request) -> web.Response:
    user_id = require_user(request)
    user_root = _get_workspace(request, user_id)
    rel_path = request.query.get("path", "")

    if not rel_path:
        return error_json(400, "path parameter required")

    try:
        target = _safe_resolve(user_root, rel_path)
    except ValueError as e:
        return error_json(400, str(e))

    if not target.exists():
        return error_json(404, f"not found: {rel_path}")
    if not target.is_file():
        return error_json(400, f"not a file: {rel_path}")

    size = target.stat().st_size
    if size > _get_max_file_size(request):
        return error_json(413, f"file too large ({size} bytes), use /v1/files/download instead")

    raw = target.read_bytes()
    try:
        text = raw.decode("utf-8")
        return web.json_response({
            "path": rel_path,
            "content": text,
            "encoding": "utf-8",
            "size": size,
        })
    except UnicodeDecodeError:
        return web.json_response({
            "path": rel_path,
            "content": base64.b64encode(raw).decode("ascii"),
            "encoding": "base64",
            "size": size,
        })


async def handle_write(request: web.Request) -> web.Response:
    user_id = require_user(request)
    user_root = _get_workspace(request, user_id)

    try:
        body = await request.json()
    except Exception:
        return error_json(400, "invalid JSON body")

    rel_path = body.get("path", "")
    content = body.get("content", "")
    encoding = body.get("encoding", "utf-8")

    if not rel_path:
        return error_json(400, "path is required")

    try:
        target = _safe_resolve(user_root, rel_path)
    except ValueError as e:
        return error_json(400, str(e))

    target.parent.mkdir(parents=True, exist_ok=True)

    if encoding == "base64":
        data = base64.b64decode(content)
    else:
        data = content.encode("utf-8")

    # Atomic write
    fd, tmp_path = tempfile.mkstemp(dir=str(target.parent))
    try:
        os.write(fd, data)
        os.close(fd)
        os.replace(tmp_path, str(target))
    except Exception:
        os.close(fd) if not os.get_inheritable(fd) else None
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise

    return web.json_response(_entry(user_root, target))


async def handle_download(request: web.Request) -> web.StreamResponse:
    user_id = require_user(request)
    user_root = _get_workspace(request, user_id)
    rel_path = request.query.get("path", "")

    if not rel_path:
        raise web.HTTPBadRequest(text="path parameter required")

    try:
        target = _safe_resolve(user_root, rel_path)
    except ValueError as e:
        raise web.HTTPBadRequest(text=str(e))

    if not target.exists() or not target.is_file():
        raise web.HTTPNotFound(text=f"not found: {rel_path}")

    mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    size = target.stat().st_size

    resp = web.StreamResponse(
        status=200,
        headers={
            "Content-Type": mime,
            "Content-Length": str(size),
            "Content-Disposition": f'attachment; filename="{target.name}"',
        },
    )
    await resp.prepare(request)

    with open(target, "rb") as f:
        while True:
            chunk = f.read(DOWNLOAD_CHUNK_SIZE)
            if not chunk:
                break
            await resp.write(chunk)

    return resp


async def handle_upload(request: web.Request) -> web.Response:
    user_id = require_user(request)
    user_root = _get_workspace(request, user_id)

    reader = await request.multipart()
    target_dir = user_root
    uploaded: list[dict[str, Any]] = []

    while True:
        part = await reader.next()
        if part is None:
            break

        if part.name == "path":
            rel = (await part.read()).decode("utf-8").strip()
            if rel:
                try:
                    target_dir = _safe_resolve(user_root, rel)
                except ValueError as e:
                    return error_json(400, str(e))
                target_dir.mkdir(parents=True, exist_ok=True)
            continue

        if part.name in ("file", "files", "files[]"):
            filename = part.filename or f"upload_{uuid_hex()}"
            filename = _safe_filename(filename)
            dest = target_dir / filename

            size = 0
            fd, tmp_path = tempfile.mkstemp(dir=str(target_dir))
            try:
                while True:
                    chunk = await part.read_chunk(65536)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > _get_max_file_size(request):
                        os.close(fd)
                        os.unlink(tmp_path)
                        return error_json(413, f"file too large (max {_get_max_file_size(request)} bytes)")
                    os.write(fd, chunk)
                os.close(fd)
                os.replace(tmp_path, str(dest))
            except Exception:
                with SuppressOsError():
                    os.close(fd)
                with SuppressOsError():
                    os.unlink(tmp_path)
                raise

            uploaded.append(_entry(user_root, dest))

    return web.json_response({"uploaded": uploaded})


async def handle_mkdir(request: web.Request) -> web.Response:
    user_id = require_user(request)
    user_root = _get_workspace(request, user_id)

    try:
        body = await request.json()
    except Exception:
        return error_json(400, "invalid JSON body")

    rel_path = body.get("path", ".")
    name = body.get("name", "")

    if name:
        rel_path = f"{rel_path}/{name}" if rel_path and rel_path != "." else name

    if not rel_path:
        return error_json(400, "path or name required")

    try:
        target = _safe_resolve(user_root, rel_path)
    except ValueError as e:
        return error_json(400, str(e))

    target.mkdir(parents=True, exist_ok=True)
    return web.json_response(_entry(user_root, target))


async def handle_rename(request: web.Request) -> web.Response:
    user_id = require_user(request)
    user_root = _get_workspace(request, user_id)

    try:
        body = await request.json()
    except Exception:
        return error_json(400, "invalid JSON body")

    src_path = body.get("src") or body.get("path", "")
    dst_path = body.get("dst") or ""
    new_name = body.get("newName", "")

    if not src_path:
        return error_json(400, "src/path is required")

    try:
        src = _safe_resolve(user_root, src_path)
    except ValueError as e:
        return error_json(400, str(e))

    if not src.exists():
        return error_json(404, f"not found: {src_path}")

    if new_name:
        dst_path = str(src.parent.relative_to(user_root.resolve()) / new_name)

    if not dst_path:
        return error_json(400, "dst or newName is required")

    try:
        dst = _safe_resolve(user_root, dst_path)
    except ValueError as e:
        return error_json(400, str(e))

    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)

    return web.json_response({
        "src": src_path,
        "dst": dst_path,
        "entry": _entry(user_root, dst),
    })


async def handle_delete(request: web.Request) -> web.Response:
    user_id = require_user(request)
    user_root = _get_workspace(request, user_id)
    rel_path = request.query.get("path", "")
    recursive = request.query.get("recursive", "0") == "1"

    if not rel_path:
        return error_json(400, "path parameter required")

    try:
        target = _safe_resolve(user_root, rel_path)
    except ValueError as e:
        return error_json(400, str(e))

    if not target.exists():
        return error_json(404, f"not found: {rel_path}")

    if target.is_dir():
        if not recursive and any(target.iterdir()):
            return error_json(400, "directory not empty; use recursive=1")
        shutil.rmtree(target)
    else:
        target.unlink()

    return web.json_response({"deleted": True, "path": rel_path})


async def handle_copy(request: web.Request) -> web.Response:
    user_id = require_user(request)
    user_root = _get_workspace(request, user_id)

    try:
        body = await request.json()
    except Exception:
        return error_json(400, "invalid JSON body")

    src_path = body.get("src", "")
    dst_path = body.get("dst", "")

    if not src_path or not dst_path:
        return error_json(400, "src and dst are required")

    try:
        src = _safe_resolve(user_root, src_path)
        dst = _safe_resolve(user_root, dst_path)
    except ValueError as e:
        return error_json(400, str(e))

    if not src.exists():
        return error_json(404, f"not found: {src_path}")

    dst.parent.mkdir(parents=True, exist_ok=True)

    if src.is_dir():
        shutil.copytree(src, dst, symlinks=False, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)

    return web.json_response({
        "src": src_path,
        "dst": dst_path,
        "entry": _entry(user_root, dst),
    })


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------


def uuid_hex() -> str:
    import uuid
    return uuid.uuid4().hex[:12]


def _safe_filename(name: str) -> str:
    """Sanitize a filename: strip path separators, limit length."""
    name = name.replace("/", "_").replace("\\", "_").replace("\x00", "")
    if not name or name.startswith("."):
        name = f"upload_{uuid_hex()}"
    return name[:255]


class SuppressOsError:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return True


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_routes(app: web.Application) -> None:
    app.router.add_get("/v1/files/list", handle_list)
    app.router.add_get("/v1/files/stat", handle_stat)
    app.router.add_get("/v1/files/read", handle_read)
    app.router.add_put("/v1/files/write", handle_write)
    app.router.add_get("/v1/files/download", handle_download)
    app.router.add_post("/v1/files/upload", handle_upload)
    app.router.add_post("/v1/files/mkdir", handle_mkdir)
    app.router.add_post("/v1/files/rename", handle_rename)
    app.router.add_delete("/v1/files/delete", handle_delete)
    app.router.add_post("/v1/files/copy", handle_copy)
