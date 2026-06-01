import { type ModelInfo, type UserProfile } from '../types/index'
import type { OrchestratorEvent, TaskNode } from '../types/orchestrator'

const API_BASE = ''

// ── Health Check ──

export async function checkHealth(): Promise<{ status: string; timestamp?: string }> {
  try {
    const res = await fetch(`${API_BASE}/health`)
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    return await res.json()
  } catch {
    return { status: 'unhealthy' }
  }
}

// ── User Profile ──

export async function fetchProfile(username: string): Promise<UserProfile | null> {
  try {
    const res = await fetch(`${API_BASE}/v1/me`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    return await res.json()
  } catch {
    return null
  }
}

// ── Models ──

export async function listModels(username: string): Promise<ModelInfo[]> {
  try {
    const res = await fetch(`${API_BASE}/v1/models`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    // OpenAI-style: { data: [...] }
    return Array.isArray(data?.data) ? data.data : []
  } catch {
    return []
  }
}

// ── Sessions ──

export interface ApiSession {
  id: string
  title: string
  messages: ApiMessage[]
  created_at?: number
  updated_at?: number
}

export interface ApiMessage {
  role: string
  content: string
  timestamp?: number
  stopped?: boolean
}

export async function listSessions(username: string): Promise<ApiSession[]> {
  try {
    const res = await fetch(`${API_BASE}/v1/sessions`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    return Array.isArray(data?.data) ? data.data : []
  } catch {
    return []
  }
}

export async function getSession(username: string, id: string): Promise<ApiSession | null> {
  try {
    const res = await fetch(`${API_BASE}/v1/sessions/${id}`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    return await res.json()
  } catch {
    return null
  }
}

export async function deleteSessionFromApi(username: string, id: string): Promise<boolean> {
  try {
    const res = await fetch(`${API_BASE}/v1/sessions/${id}`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${username}` },
    })
    return res.ok
  } catch {
    return false
  }
}

// ── Chat ──

export interface ToolEvent {
  phase: 'calling' | 'completed' | 'error'
  name: string
  call_id: string
  arguments?: Record<string, unknown>
  error?: string
}

export async function streamChat(
  username: string,
  sessionId: string,
  messages: { role: string; content: string }[],
  onChunk: (text: string) => void,
  onDone: () => void,
  onError: (err: string) => void,
  model?: string,
  onTool?: (ev: ToolEvent) => void,
) {
  let heartbeatTimer: ReturnType<typeof setInterval> | null = null
  let lastDataTime = Date.now()
  const HEARTBEAT_INTERVAL = 10000

  heartbeatTimer = setInterval(() => {
    if (Date.now() - lastDataTime > HEARTBEAT_INTERVAL) {
      // heartbeat: no-op, just keeps the connection alive on client side
    }
  }, HEARTBEAT_INTERVAL)

  try {
    const idx = sessionId.lastIndexOf(':')
    const rawSessionId = idx !== -1 ? sessionId.slice(idx + 1) : sessionId
    const body: Record<string, unknown> = {
      stream: true,
      session_id: rawSessionId,
      messages,
    }
    if (model) body.model = model

    const res = await fetch(`${API_BASE}/v1/chat/completions`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${username}`,
      },
      body: JSON.stringify(body),
    })

    if (!res.ok) {
      throw new Error(`HTTP ${res.status}: ${res.statusText}`)
    }

    const reader = res.body?.getReader()
    if (!reader) throw new Error('No response body')

    const decoder = new TextDecoder()
    let buffer = ''

    // SSE events are separated by a blank line. Each event may carry
    // `event:` and `data:` lines. Accumulate bytes and dispatch per-event.
    const flushEvent = (block: string) => {
      let eventName = 'message'
      const dataParts: string[] = []
      for (const rawLine of block.split('\n')) {
        const line = rawLine.replace(/\r$/, '')
        if (line.startsWith('event:')) {
          eventName = line.slice(6).trim()
        } else if (line.startsWith('data:')) {
          dataParts.push(line.slice(5).replace(/^ /, ''))
        }
      }
      const data = dataParts.join('\n')
      if (!data) return

      if (eventName === 'tool_call') {
        if (!onTool) return
        try {
          const ev = JSON.parse(data) as ToolEvent
          onTool(ev)
        } catch {
          // ignore malformed tool event
        }
        return
      }

      // default event: OpenAI chat.completion.chunk
      if (data === '[DONE]') return
      try {
        const json = JSON.parse(data)
        const delta = json?.choices?.[0]?.delta?.content
        if (delta) onChunk(delta)
      } catch {
        // skip malformed lines
      }
    }

    while (true) {
      const { done, value } = await reader.read()
      if (done) break

      lastDataTime = Date.now()
      buffer += decoder.decode(value, { stream: true })

      let sepIdx: number
      while ((sepIdx = buffer.indexOf('\n\n')) !== -1) {
        const block = buffer.slice(0, sepIdx)
        buffer = buffer.slice(sepIdx + 2)
        if (block.trim()) flushEvent(block)
      }
    }

    if (buffer.trim()) flushEvent(buffer)

    onDone()
  } catch (err) {
    onError(err instanceof Error ? err.message : String(err))
  } finally {
    if (heartbeatTimer) clearInterval(heartbeatTimer)
  }
}

export async function cancelChatCompletion(
  username: string,
  sessionId: string,
): Promise<boolean> {
  try {
    const idx = sessionId.lastIndexOf(':')
    const rawSessionId = idx !== -1 ? sessionId.slice(idx + 1) : sessionId
    const res = await fetch(`${API_BASE}/v1/chat/completions/cancel`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${username}`,
      },
      body: JSON.stringify({
        session_id: rawSessionId,
      }),
    })
    if (!res.ok) return false
    const data = await res.json().catch(() => null)
    return !!data?.stopped || !!data?.cancelled
  } catch {
    return false
  }
}

// ── Admin ──

export interface AiOpsIncident {
  id: string
  source?: string
  status: string
  title: string
  severity: string
  service: string
  received_at?: string
  group_key?: string
  common_labels?: Record<string, string>
  common_annotations?: Record<string, string>
  alerts?: Array<{
    status: string
    labels: Record<string, string>
    annotations: Record<string, string>
    starts_at?: string
    ends_at?: string
    generator_url?: string
    fingerprint?: string
  }>
}

export interface AiOpsEvidenceItem {
  label: string
  value: string
  raw_value: number | null
  state: 'good' | 'bad' | 'warn' | 'neutral'
  query: string
  ok: boolean
  error?: string
}

export interface AiOpsResourceItem extends AiOpsEvidenceItem {
  risk: string
}

export interface AiOpsGpuItem {
  gpu: string
  device: string
  model: string
  uuid: string
  util: number | null
  util_text: string
  util_peak: number | null
  util_peak_text: string
  memory_used_mb: number | null
  memory_total_mb: number | null
  memory_text: string
  memory_ratio: number | null
  memory_percent_text: string
  temperature: number | null
  temperature_text: string
  power_watts: number | null
  power_text: string
  state: 'good' | 'bad' | 'warn' | 'neutral'
  risk: string
}

export interface AiOpsServer {
  host: string
  name: string
  instances: string[]
  roles: string[]
}

export async function listAiOpsIncidents(username: string, limit = 50): Promise<AiOpsIncident[]> {
  try {
    const res = await fetch(`${API_BASE}/v1/aiops/incidents?limit=${limit}`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    return Array.isArray(data?.data) ? data.data : []
  } catch {
    return []
  }
}

export async function fetchPrometheusEvidence(
  username: string,
  service: string,
  window = '5m',
): Promise<AiOpsEvidenceItem[]> {
  if (service === 'unknown') return []
  try {
    const params = new URLSearchParams({ service: service || '__all__', window })
    const res = await fetch(`${API_BASE}/v1/aiops/prometheus/evidence?${params.toString()}`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    return Array.isArray(data?.data) ? data.data : []
  } catch {
    return []
  }
}

export async function fetchPrometheusResources(
  username: string,
  service: string,
  window = '5m',
): Promise<AiOpsResourceItem[]> {
  if (service === 'unknown') return []
  try {
    const params = new URLSearchParams({ service: service || '__all__', window })
    const res = await fetch(`${API_BASE}/v1/aiops/prometheus/resources?${params.toString()}`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    return Array.isArray(data?.data) ? data.data : []
  } catch {
    return []
  }
}

export async function fetchPrometheusGpus(username: string, host = ''): Promise<AiOpsGpuItem[]> {
  try {
    const params = host ? `?${new URLSearchParams({ host }).toString()}` : ''
    const res = await fetch(`${API_BASE}/v1/aiops/prometheus/gpus${params}`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    return Array.isArray(data?.data) ? data.data : []
  } catch {
    return []
  }
}

export async function listAiOpsServers(username: string): Promise<AiOpsServer[]> {
  try {
    const res = await fetch(`${API_BASE}/v1/aiops/prometheus/servers`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    return Array.isArray(data?.data) ? data.data : []
  } catch {
    return []
  }
}

export async function fetchServerStatus(username: string, host: string): Promise<AiOpsResourceItem[]> {
  if (!host) return []
  try {
    const params = new URLSearchParams({ host })
    const res = await fetch(`${API_BASE}/v1/aiops/prometheus/server-status?${params.toString()}`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    return Array.isArray(data?.data) ? data.data : []
  } catch {
    return []
  }
}

import type { AdminUser, AdminUserDetail, SystemTool, SystemSkill } from '../types/index'

function adminHeaders(username: string) {
  return { Authorization: `Bearer ${username}`, 'Content-Type': 'application/json' }
}

export async function adminListUsers(username: string, status?: string): Promise<AdminUser[]> {
  const url = status ? `/v1/admin/users?status=${encodeURIComponent(status)}` : '/v1/admin/users'
  const res = await fetch(url, { headers: adminHeaders(username) })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export async function adminCreateUser(username: string, user_id: string, display_name?: string): Promise<AdminUser> {
  const res = await fetch('/v1/admin/users', {
    method: 'POST',
    headers: adminHeaders(username),
    body: JSON.stringify({ user_id, display_name }),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export async function adminGetUser(username: string, userId: string): Promise<AdminUserDetail> {
  const res = await fetch(`/v1/admin/users/${encodeURIComponent(userId)}`, { headers: adminHeaders(username) })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export async function adminPatchUser(
  username: string,
  userId: string,
  patch: { status?: string; display_name?: string; is_admin?: boolean },
): Promise<AdminUser> {
  const res = await fetch(`/v1/admin/users/${encodeURIComponent(userId)}`, {
    method: 'PATCH',
    headers: adminHeaders(username),
    body: JSON.stringify(patch),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export async function adminDisableUser(username: string, userId: string): Promise<void> {
  const res = await fetch(`/v1/admin/users/${encodeURIComponent(userId)}`, {
    method: 'DELETE',
    headers: adminHeaders(username),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
}

export async function adminPutToolPermission(
  username: string,
  userId: string,
  toolName: string,
  effect: 'allow' | 'deny',
): Promise<void> {
  const res = await fetch(`/v1/admin/users/${encodeURIComponent(userId)}/tools/${encodeURIComponent(toolName)}`, {
    method: 'PUT',
    headers: adminHeaders(username),
    body: JSON.stringify({ effect }),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
}

export async function adminDeleteToolPermission(username: string, userId: string, toolName: string): Promise<void> {
  const res = await fetch(`/v1/admin/users/${encodeURIComponent(userId)}/tools/${encodeURIComponent(toolName)}`, {
    method: 'DELETE',
    headers: adminHeaders(username),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
}

export async function adminPutSkillPermission(
  username: string,
  userId: string,
  skillName: string,
  enabled: boolean,
): Promise<void> {
  const res = await fetch(`/v1/admin/users/${encodeURIComponent(userId)}/skills/${encodeURIComponent(skillName)}`, {
    method: 'PUT',
    headers: adminHeaders(username),
    body: JSON.stringify({ enabled }),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
}

export async function adminDeleteSkillPermission(username: string, userId: string, skillName: string): Promise<void> {
  const res = await fetch(`/v1/admin/users/${encodeURIComponent(userId)}/skills/${encodeURIComponent(skillName)}`, {
    method: 'DELETE',
    headers: adminHeaders(username),
  })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
}

export async function adminListAllTools(username: string): Promise<SystemTool[]> {
  const res = await fetch('/v1/admin/tools', { headers: adminHeaders(username) })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

export async function adminListAllSkills(username: string): Promise<SystemSkill[]> {
  const res = await fetch('/v1/admin/skills', { headers: adminHeaders(username) })
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  return res.json()
}

// ── Auth ──

import CryptoJS from 'crypto-js'

function encryptPassword(password: string, keyHex: string): string {
  const key = CryptoJS.enc.Utf8.parse(keyHex)
  const iv = CryptoJS.lib.WordArray.random(16)
  const encrypted = CryptoJS.AES.encrypt(password, key, {
    iv,
    mode: CryptoJS.mode.CFB,
    padding: CryptoJS.pad.NoPadding,
  })
  const combined = CryptoJS.lib.WordArray.create(iv.words.concat(encrypted.ciphertext.words))
  combined.sigBytes = iv.sigBytes + encrypted.ciphertext.sigBytes
  return CryptoJS.enc.Base64.stringify(combined)
}

const AD_AUTH_URL = '/ads/do/auths'
const AD_KEY = '957SZ@!GauiagCSH'

const LOCAL_PASSWORD = 'admin'

export async function loginWithPassword(userId: string, password: string): Promise<string> {
  if (password !== LOCAL_PASSWORD) {
    throw new Error('密码错误')
  }
  // Verify the user exists by calling the profile endpoint
  const res = await fetch(`${API_BASE}/v1/me`, {
    headers: { Authorization: `Bearer ${userId}` },
  })
  if (!res.ok) {
    throw new Error('用户不存在或无权限')
  }
  return userId
}

// ── Orchestrator ──

export function connectOrchestratorEvents(
  username: string,
  sessionId: string,
  onEvent: (event: OrchestratorEvent) => void,
): () => void {
  const idx = sessionId.lastIndexOf(':')
  const rawSessionId = idx !== -1 ? sessionId.slice(idx + 1) : sessionId
  const url = `${API_BASE}/v1/sessions/${rawSessionId}/orchestrator/events`

  let stopped = false
  let retryDelay = 1000
  const MAX_RETRY_DELAY = 30000

  const connect = async () => {
    while (!stopped) {
      const controller = new AbortController()
      // Store abort so outer cleanup can cancel the in-flight fetch
      currentAbort = controller.abort.bind(controller)

      try {
        const res = await fetch(url, {
          headers: { Authorization: `Bearer ${username}` },
          signal: controller.signal,
        })

        if (!res.ok) {
          console.warn('orchestrator events not available:', res.status)
          return  // non-retriable (auth error, 404, etc.)
        }

        const reader = res.body?.getReader()
        if (!reader) return

        const decoder = new TextDecoder()
        let lineBuf = ''
        let eventType = ''

        retryDelay = 1000  // reset on successful connection

        while (!stopped) {
          const { done, value } = await reader.read()
          if (done) break

          lineBuf += decoder.decode(value, { stream: true })

          let lineEnd: number
          while ((lineEnd = lineBuf.indexOf('\n')) !== -1) {
            const line = lineBuf.slice(0, lineEnd).replace(/\r$/, '')
            lineBuf = lineBuf.slice(lineEnd + 1)

            if (line === '') {
              // Empty line = end of SSE message; reset eventType for next message
              eventType = ''
            } else if (line.startsWith('event:')) {
              eventType = line.slice(6).trim()
            } else if (line.startsWith('data:')) {
              const dataStr = line.slice(5).replace(/^ /, '')
              if (!dataStr) continue
              try {
                const data = JSON.parse(dataStr)
                onEvent({ type: eventType as OrchestratorEvent['type'], data })
              } catch { /* ignore malformed JSON */ }
            }
          }
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') {
          return  // intentional cleanup
        }
        console.warn('orchestrator SSE error, retrying in', retryDelay, 'ms:', err)
      }

      if (!stopped) {
        await new Promise((r) => setTimeout(r, retryDelay))
        retryDelay = Math.min(retryDelay * 2, MAX_RETRY_DELAY)
      }
    }
  }

  let currentAbort: (() => void) | null = null
  connect()

  return () => {
    stopped = true
    currentAbort?.()
  }
}

export interface OrchestratorStateResponse {
  nodes: TaskNode[]
}

export async function fetchOrchestratorState(
  username: string,
  sessionId: string,
): Promise<OrchestratorStateResponse | null> {
  try {
    const idx = sessionId.lastIndexOf(':')
    const rawSessionId = idx !== -1 ? sessionId.slice(idx + 1) : sessionId
    const res = await fetch(`${API_BASE}/v1/sessions/${rawSessionId}/orchestrator/state`, {
      headers: { Authorization: `Bearer ${username}` },
    })
    if (!res.ok) return null
    const data = await res.json()
    const taskTree = data?.task_tree
    if (!taskTree?.tasks) return null
    const nodes: TaskNode[] = Object.values(taskTree.tasks) as TaskNode[]
    return { nodes }
  } catch {
    return null
  }
}

export async function loginWithAD(username: string, password: string): Promise<string> {
  const encryptedPwd = encryptPassword(password, AD_KEY)

  const body = new URLSearchParams()
  body.append('user', username)
  body.append('pwd', encryptedPwd)

  const res = await fetch(AD_AUTH_URL, {
    method: 'POST',
    headers: {
      'accept': 'application/json',
      'Content-Type': 'application/x-www-form-urlencoded',
      'Authorization': 'Basic Y29tbW9uOmNvbW1vbiFAIyQ=',
    },
    body: body.toString(),
  })

  if (!res.ok) {
    let msg = '登录失败'
    try {
      const data = await res.json()
      if (data?.message === 'wrong password') msg = '密码错误'
      else if (data?.message === 'user not existed') msg = '账户不存在'
      else if (data?.error_code === '504') msg = '登录错误，请稍后再试'
      else if (data?.message) msg = data.message
    } catch { /* ignore */ }
    throw new Error(msg)
  }

  const data = await res.json()
  if (data?.error_code === '504') throw new Error('登录错误，请稍后再试或联系管理员')
  if (!data || data.error_code) throw new Error(data?.message || '登录失败')

  return username
}
