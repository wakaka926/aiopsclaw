import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import { Session, Message, AuthState, HealthStatus, ModelInfo, ToolCallState, UserProfile } from './types/index'
import { TaskNode, SubagentStatus, ConflictInfo, OrchestratorEvent, OrchestratorTab } from './types/orchestrator'
import { v4 as uuidv4 } from 'uuid'
import { listSessions, getSession, deleteSessionFromApi, listModels, fetchProfile, ToolEvent } from './utils/api'

type Model = ModelInfo
type Theme = 'dark' | 'light'
let sessionLoadSeq = 0

interface ChatStore {
  auth: AuthState
  profile: UserProfile | null
  sessions: Session[]
  activeSessionId: string | null
  models: Model[]
  activeModel: string
  health: HealthStatus
  theme: Theme
  setAuth: (auth: AuthState) => void
  setProfile: (profile: UserProfile | null) => void
  logout: () => void
  createSession: () => string
  deleteSession: (id: string) => void
  setActiveSession: (id: string) => void
  setModels: (models: Model[]) => void
  setActiveModel: (model: string) => void
  setHealth: (health: HealthStatus) => void
  setTheme: (theme: Theme) => void
  toggleTheme: () => void
  addMessage: (sessionId: string, message: Message) => void
  updateLastMessage: (sessionId: string, content: string, streaming: boolean, stopped?: boolean) => void
  applyToolEvent: (sessionId: string, event: ToolEvent) => void
  // ── Orchestrator ──
  orchNodes: TaskNode[]
  orchSubagents: SubagentStatus[]
  orchConflicts: ConflictInfo[]
  orchActive: boolean
  orchProgress: number
  orchSummary: string
  orchPanelOpen: boolean
  orchActiveTab: OrchestratorTab
  setOrchestratorEvent: (event: OrchestratorEvent) => void
  toggleOrchestratorPanel: () => void
  setOrchestratorTab: (tab: OrchestratorTab) => void
  clearOrchestrator: () => void
  getActiveSession: () => Session | null
  loadSessions: () => Promise<void>
  loadSessionMessages: (sessionId: string) => Promise<void>
  loadModels: () => Promise<void>
  loadProfile: () => Promise<void>
}

/** Extract a human-readable fallback from a session ID like
 * ``api:liujinlong:uuid`` → ``uuid`` or ``websocket:uuid`` → ``uuid``. */
function fallbackId(id: string): string {
  const idx = id.lastIndexOf(':')
  return idx !== -1 ? id.slice(idx + 1) : id
}

function stripTimePrefix(content: string): string {
  return content.replace(/^\s*\[Message Time:[^\]]*\]\s*\n?/, '')
}

function apiToMessage(
  apiMsg: { role: string; content: string; timestamp?: number; stopped?: boolean },
  sessionId: string,
  index: number,
): Message {
  return {
    id: `${sessionId}-${index}-${apiMsg.role}-${apiMsg.timestamp ?? 'remote'}`,
    role: apiMsg.role as 'user' | 'assistant',
    content: stripTimePrefix(apiMsg.content),
    timestamp: apiMsg.timestamp ?? Date.now(),
    stopped: apiMsg.stopped,
  }
}

function apiSessionToNative(api: {
  id: string
  title: string
  messages?: { role: string; content: string; timestamp?: number }[]
  created_at?: number
  updated_at?: number
}): Session {
  const messages = api.messages?.map((msg, index) => apiToMessage(msg, api.id, index)) ?? []
  return {
    id: api.id,
    title: api.title || fallbackId(api.id),
    messages,
    createdAt: api.created_at ?? Date.now(),
    updatedAt: api.updated_at ?? Date.now(),
  }
}

function mergeSessions(remote: Session[], local: Session[]): Session[] {
  const localById = new Map(local.map((sess) => [sess.id, sess]))
  const remoteIds = new Set(remote.map((sess) => sess.id))

  const merged = remote.map((sess) => {
    const localSess = localById.get(sess.id)
    if (!localSess) return sess
    const keepLocalMessages = localSess.messages.some((msg) => msg.streaming)
    return {
      ...sess,
      messages: keepLocalMessages ? localSess.messages : [],
    }
  })

  const localOnly = local.filter((sess) => (
    !remoteIds.has(sess.id) && sess.messages.some((msg) => msg.streaming)
  ))
  return [...localOnly, ...merged]
}

export const useChatStore = create<ChatStore>()(
  persist(
    (set, get) => ({
      auth: { token: null, username: null },
      profile: null,
      sessions: [],
      activeSessionId: null,
      models: [],
      activeModel: '',
      health: { status: 'unknown' },
      theme: 'light',

      setAuth: (auth) => set({ auth }),

      setProfile: (profile) => set({ profile }),

      logout: () =>
        set({
          auth: { token: null, username: null },
          profile: null,
          sessions: [],
          activeSessionId: null,
          models: [],
          activeModel: '',
          health: { status: 'unknown' },
        }),

      createSession: () => {
        const id = uuidv4()
        const session: Session = {
          id,
          title: '新会话',
          messages: [],
          createdAt: Date.now(),
          updatedAt: Date.now(),
        }
        set((s) => ({ sessions: [session, ...s.sessions], activeSessionId: id }))
        return id
      },

      deleteSession: async (id) => {
        const username = get().auth.username
        if (!username) return
        // Try API delete first, ignore errors (local cleanup always happens)
        await deleteSessionFromApi(username, id)
        set((s) => {
          const sessions = s.sessions.filter((s) => s.id !== id)
          const activeSessionId =
            s.activeSessionId === id ? (sessions[0]?.id ?? null) : s.activeSessionId
          return { sessions, activeSessionId }
        })
      },

      setActiveSession: (id) => set((s) => ({
        activeSessionId: id,
        sessions: s.sessions.map((sess) => (
          sess.id === id && !sess.messages.some((msg) => msg.streaming)
            ? { ...sess, messages: [] }
            : sess
        )),
      })),

      setModels: (models) => {
        const { activeModel } = get()
        if (!activeModel && models.length > 0) {
          set({ models, activeModel: models[0].id })
        } else {
          set({ models })
        }
      },

      setActiveModel: (model) => set({ activeModel: model }),

      // ── Orchestrator ──
      orchNodes: [],
      orchSubagents: [],
      orchConflicts: [],
      orchActive: false,
      orchProgress: 0,
      orchSummary: '',
      orchPanelOpen: false,
      orchActiveTab: 'tree',

      setOrchestratorEvent: (event) => set((s) => {
        const data = event.data
        switch (event.type) {
          case 'task_tree_updated': {
            const nodes = data.nodes as TaskNode[]
            const done = nodes.filter((n) => n.status === 'done' || n.status === 'failed' || n.status === 'cancelled').length
            const total = nodes.length
            return {
              orchNodes: nodes,
              orchActive: true,
              orchProgress: total > 0 ? done / total : 0,
              orchPanelOpen: true,
            }
          }
          case 'subagent_status': {
            const agent = data as unknown as SubagentStatus
            const existing = s.orchSubagents.filter((a) => a.agent_id !== agent.agent_id)
            const updated = [...existing, agent]
            return {
              orchSubagents: updated,
              // orchActive is driven by task_tree_updated (activate) and
              // orchestrator_completed (deactivate) — not by subagent terminal states,
              // because subagents may finish before the orchestrator dispatches more tasks.
              orchPanelOpen: s.orchPanelOpen || existing.length === 0,
            }
          }
          case 'conflict_detected': {
            const conflict = data as unknown as ConflictInfo
            return { orchConflicts: [...s.orchConflicts, conflict] }
          }
          case 'orchestrator_completed': {
            return {
              orchActive: false,
              orchProgress: 1,
              orchSummary: (data.summary as string) || '',
            }
          }
          default:
            return {}
        }
      }),

      toggleOrchestratorPanel: () => set((s) => ({ orchPanelOpen: !s.orchPanelOpen })),

      setOrchestratorTab: (tab) => set({ orchActiveTab: tab }),

      clearOrchestrator: () => set({
        orchNodes: [],
        orchSubagents: [],
        orchConflicts: [],
        orchActive: false,
        orchProgress: 0,
        orchSummary: '',
        orchPanelOpen: false,
        orchActiveTab: 'tree',
      }),

      setHealth: (health) => set({ health }),

      setTheme: (theme) => {
        document.documentElement.dataset.theme = theme
        set({ theme })
      },

      toggleTheme: () => {
        const next: Theme = get().theme === 'dark' ? 'light' : 'dark'
        document.documentElement.dataset.theme = next
        set({ theme: next })
      },

      addMessage: (sessionId, message) =>
        set((s) => ({
          sessions: s.sessions.some((sess) => sess.id === sessionId)
            ? s.sessions.map((sess) =>
              sess.id === sessionId
              ? {
                  ...sess,
                  messages: [...sess.messages, message],
                  updatedAt: Date.now(),
                  title:
                    sess.messages.length === 0 && message.role === 'user'
                      ? message.content.slice(0, 30) || sess.title
                      : sess.title,
                }
              : sess
            )
            : [{
                id: sessionId,
                title: message.role === 'user' ? (message.content.slice(0, 30) || '新会话') : '新会话',
                messages: [message],
                createdAt: Date.now(),
                updatedAt: Date.now(),
              }, ...s.sessions],
        })),

      updateLastMessage: (sessionId, content, streaming, stopped) =>
        set((s) => ({
          sessions: s.sessions.map((sess) => {
            if (sess.id !== sessionId) return sess
            const messages = [...sess.messages]
            const last = messages[messages.length - 1]
            if (last && last.role === 'assistant') {
              messages[messages.length - 1] = {
                ...last,
                content,
                streaming,
                ...(stopped === undefined ? {} : { stopped }),
              }
            }
            return { ...sess, messages, updatedAt: Date.now() }
          }),
        })),

      applyToolEvent: (sessionId, event) =>
        set((s) => ({
          sessions: s.sessions.map((sess) => {
            if (sess.id !== sessionId) return sess
            const messages = [...sess.messages]
            const last = messages[messages.length - 1]
            if (!last || last.role !== 'assistant') return sess

            const existing = last.toolCalls ?? []
            const callId = event.call_id || `${event.name}-${existing.length}`
            const idx = existing.findIndex((tc) => tc.callId === callId)
            let nextCalls: ToolCallState[]

            if (event.phase === 'calling') {
              if (event.name === 'ask_user' && event.arguments?.question) {
                const entry: ToolCallState = {
                  callId,
                  name: event.name || 'tool',
                  status: 'ask',
                  startedAt: Date.now(),
                  arguments: event.arguments,
                  question: event.arguments.question as string,
                  options: event.arguments.options as string[] | undefined,
                }
                nextCalls = idx === -1 ? [...existing, entry] : existing.map((tc, i) => i === idx ? entry : tc)
              } else {
                const entry: ToolCallState = {
                  callId,
                  name: event.name || 'tool',
                  status: 'running',
                  startedAt: Date.now(),
                  arguments: event.arguments,
                }
                nextCalls = idx === -1 ? [...existing, entry] : existing.map((tc, i) => i === idx ? entry : tc)
              }
            } else {
              const status: ToolCallState['status'] = event.phase === 'error' ? 'error' : 'done'
              if (idx === -1) {
                nextCalls = [...existing, { callId, name: event.name || 'tool', status, error: event.error, startedAt: Date.now() }]
              } else {
                nextCalls = existing.map((tc, i) =>
                  i === idx ? { ...tc, status, error: event.error ?? tc.error } : tc,
                )
              }
            }

            messages[messages.length - 1] = { ...last, toolCalls: nextCalls }
            return { ...sess, messages }
          }),
        })),

      getActiveSession: () => {
        const { sessions, activeSessionId } = get()
        return sessions.find((s) => s.id === activeSessionId) ?? null
      },

      loadSessions: async () => {
        const username = get().auth.username
        if (!username) return
        const apiSessions = await listSessions(username)
        const nativeSessions = apiSessions.map(apiSessionToNative)
        let nextActiveSessionId: string | null = null
        set((s) => ({
          sessions: mergeSessions(nativeSessions, s.sessions),
          activeSessionId: (() => {
            nextActiveSessionId =
              s.activeSessionId && (nativeSessions.some((sess) => sess.id === s.activeSessionId) || s.sessions.some((sess) => sess.id === s.activeSessionId))
                ? s.activeSessionId
                : nativeSessions[0]?.id ?? s.sessions[0]?.id ?? null
            return nextActiveSessionId
          })(),
        }))
        if (nextActiveSessionId) {
          await get().loadSessionMessages(nextActiveSessionId)
        }
      },

      loadSessionMessages: async (sessionId) => {
        const username = get().auth.username
        if (!username) return
        const seq = ++sessionLoadSeq
        const apiSession = await getSession(username, sessionId)
        if (seq !== sessionLoadSeq && get().activeSessionId === sessionId) return
        if (apiSession === null) {
          set((s) => {
            const sessions = s.sessions.filter((sess) => sess.id !== sessionId)
            return {
              sessions,
              activeSessionId: s.activeSessionId === sessionId ? (sessions[0]?.id ?? null) : s.activeSessionId,
            }
          })
          return
        }
        const native = apiSessionToNative(apiSession)
        set((s) => ({
          sessions: s.sessions.map((sess) => {
            if (sess.id !== sessionId) return sess
            const hasStreaming = sess.messages.some((msg) => msg.streaming)
            if (hasStreaming) {
              return sess
            }
            // Preserve client-side-only fields (toolCalls, ask status)
            // that the server doesn't store but the UI needs.
            const mergedMessages = native.messages.map((msg, i) => {
              const local = sess.messages[i]
              if (!local || !local.toolCalls?.length) return msg
              return { ...msg, toolCalls: local.toolCalls }
            })
            return { ...native, messages: mergedMessages }
          }),
        }))
      },

      loadModels: async () => {
        const username = get().auth.username
        if (!username) return
        const models = await listModels(username)
        set({ models, activeModel: models[0]?.id ?? '' })
      },

      loadProfile: async () => {
        const username = get().auth.username
        if (!username) return
        const profile = await fetchProfile(username)
        set({ profile })
      },
    }),
    {
      name: 'webchat-store',
      partialize: (s) => ({
        auth: s.auth,
        theme: s.theme,
      }),
    }
  )
)
