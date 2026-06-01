// File management API client. All routes are per-user, scoped by the
// Bearer token (username) to /root/.nanobot/workspace/api/<username>/.

const BASE = ''

function authHeader(username: string): Record<string, string> {
  return { Authorization: `Bearer ${username}` }
}

async function jsonOrThrow<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let msg = `HTTP ${res.status}`
    try {
      const data = await res.json()
      if (data?.error?.message) msg = data.error.message
    } catch {
      /* ignore */
    }
    throw new Error(msg)
  }
  return (await res.json()) as T
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export interface RawEntry {
  id: string
  name: string
  path: string // relative to user root, POSIX
  type: 'file' | 'folder' | 'unknown'
  size: number
  mtime: number // seconds since epoch
  is_symlink?: boolean
}

export interface ListResponse {
  path: string
  items: RawEntry[]
}

export interface ReadResponse {
  path: string
  content: string
  encoding: 'utf-8' | 'base64'
  size: number
}

// Shape consumed by @cubone/react-file-manager.
export interface CuboneFile {
  name: string
  isDirectory: boolean
  path: string // starts with '/', relative to user root
  size?: number
  updatedAt?: string
}

export function toCubone(entry: RawEntry, parent: string): CuboneFile {
  // Normalize to leading-slash-prefixed path (cubone expects "/" prefix)
  const relParent = parent === '' ? '' : parent.startsWith('/') ? parent : `/${parent}`
  const path = `${relParent}/${entry.name}`.replace(/\/+/g, '/')
  return {
    name: entry.name,
    isDirectory: entry.type === 'folder',
    path,
    size: entry.type === 'file' ? entry.size : undefined,
    updatedAt: entry.mtime ? new Date(entry.mtime * 1000).toISOString() : undefined,
  }
}

// Convert a cubone path ("/docs/a.txt") to a backend relative path ("docs/a.txt").
export function toBackendPath(cubonePath: string): string {
  return cubonePath.replace(/^\/+/, '')
}

// ---------------------------------------------------------------------------
// API calls
// ---------------------------------------------------------------------------

export async function listDir(
  username: string,
  path: string,
  hidden = false,
): Promise<ListResponse> {
  const url = `${BASE}/v1/files/list?path=${encodeURIComponent(path)}${hidden ? '&hidden=1' : ''}`
  const res = await fetch(url, { headers: authHeader(username) })
  return jsonOrThrow<ListResponse>(res)
}

// Recursively list the entire tree, returning a flat CuboneFile[].
// Cubone's FileManager needs the full file list up-front (it does client-side
// navigation). For small/medium workspaces this is fine; we cap depth to avoid
// runaway recursion on deeply nested trees.
export async function listTree(
  username: string,
  maxDepth = 6,
  hidden = false,
): Promise<CuboneFile[]> {
  const out: CuboneFile[] = []

  async function walk(relPath: string, parent: string, depth: number): Promise<void> {
    if (depth > maxDepth) return
    let page: ListResponse
    try {
      page = await listDir(username, relPath, hidden)
    } catch {
      return
    }
    for (const entry of page.items) {
      const file = toCubone(entry, parent)
      out.push(file)
      if (entry.type === 'folder' && !entry.is_symlink) {
        const childRel = relPath ? `${relPath}/${entry.name}` : entry.name
        await walk(childRel, file.path, depth + 1)
      }
    }
  }

  await walk('', '', 0)
  return out
}

export async function readFile(username: string, path: string): Promise<ReadResponse> {
  const url = `${BASE}/v1/files/read?path=${encodeURIComponent(path)}`
  const res = await fetch(url, { headers: authHeader(username) })
  return jsonOrThrow<ReadResponse>(res)
}

export async function writeFile(
  username: string,
  path: string,
  content: string,
  encoding: 'utf-8' | 'base64' = 'utf-8',
): Promise<RawEntry> {
  const res = await fetch(`${BASE}/v1/files/write`, {
    method: 'PUT',
    headers: { ...authHeader(username), 'Content-Type': 'application/json' },
    body: JSON.stringify({ path, content, encoding }),
  })
  return jsonOrThrow<RawEntry>(res)
}

export async function mkdir(username: string, path: string): Promise<RawEntry> {
  const res = await fetch(`${BASE}/v1/files/mkdir`, {
    method: 'POST',
    headers: { ...authHeader(username), 'Content-Type': 'application/json' },
    body: JSON.stringify({ path }),
  })
  return jsonOrThrow<RawEntry>(res)
}

export async function renamePath(
  username: string,
  src: string,
  newName: string,
): Promise<{ src: string; dst: string; entry: RawEntry }> {
  const res = await fetch(`${BASE}/v1/files/rename`, {
    method: 'POST',
    headers: { ...authHeader(username), 'Content-Type': 'application/json' },
    body: JSON.stringify({ src, newName }),
  })
  return jsonOrThrow(res)
}

export async function deletePath(
  username: string,
  path: string,
  recursive = true,
): Promise<{ deleted: boolean; path: string }> {
  const url = `${BASE}/v1/files/delete?path=${encodeURIComponent(path)}&recursive=${recursive ? 1 : 0}`
  const res = await fetch(url, { method: 'DELETE', headers: authHeader(username) })
  return jsonOrThrow(res)
}

export async function copyPath(
  username: string,
  src: string,
  dst: string,
): Promise<{ src: string; dst: string; entry: RawEntry }> {
  const res = await fetch(`${BASE}/v1/files/copy`, {
    method: 'POST',
    headers: { ...authHeader(username), 'Content-Type': 'application/json' },
    body: JSON.stringify({ src, dst }),
  })
  return jsonOrThrow(res)
}

// Trigger a browser download. Uses fetch+blob so we can send Authorization.
export async function downloadFile(username: string, path: string, filename?: string): Promise<void> {
  const url = `${BASE}/v1/files/download?path=${encodeURIComponent(path)}`
  const res = await fetch(url, { headers: authHeader(username) })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const blob = await res.blob()
  const a = document.createElement('a')
  const objUrl = URL.createObjectURL(blob)
  a.href = objUrl
  a.download = filename || path.split('/').pop() || 'download'
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(objUrl)
}

export const uploadUrl = `${BASE}/v1/files/upload`
