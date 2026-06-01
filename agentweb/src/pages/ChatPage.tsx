import { useEffect, useRef, useState, KeyboardEvent, useCallback, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { v4 as uuidv4 } from 'uuid'
import { format } from 'date-fns'
import { useChatStore } from '../store'
import { streamChat, checkHealth, cancelChatCompletion, connectOrchestratorEvents, fetchOrchestratorState } from '../utils/api'
import MessageBubble from '../components/MessageBubble'
import ThemeToggle from '../components/ThemeToggle'
import OrchestratorPanel from '../components/OrchestratorPanel'
import { Message, ModelInfo } from '../types/index'
import styles from './ChatPage.module.css'
import logoUrl from '../icons/logo.svg'

const SUGGESTIONS = [
  '分析 checkout 服务 5xx 告警',
  '帮我生成一次故障 RCA 报告',
  '查询最近 30 分钟的关键指标',
  '给我一个 Kubernetes 排障计划',
]
const HEALTH_INTERVAL = 60000

export default function ChatPage() {
  const navigate = useNavigate()
  const {
    auth, profile, sessions, activeSessionId, models, activeModel, health,
    logout, createSession, deleteSession, setActiveSession,
    addMessage, updateLastMessage, applyToolEvent, getActiveSession,
    loadSessions, loadSessionMessages, loadModels, setModels, setHealth, setActiveModel, loadProfile,
    orchPanelOpen, orchActive, orchNodes, orchSubagents, orchConflicts,
    toggleOrchestratorPanel, setOrchestratorEvent, clearOrchestrator,
  } = useChatStore()
  const [input, setInput] = useState('')
  const [streaming, setStreaming] = useState(false)
  const [modelOpen, setModelOpen] = useState(false)
  const [profileOpen, setProfileOpen] = useState(false)
  const messagesEndRef = useRef<HTMLDivElement>(null)
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const modelRef = useRef<HTMLDivElement>(null)
  const profileRef = useRef<HTMLDivElement>(null)
  const streamingSessionRef = useRef<string | null>(null)
  const orchCleanupRef = useRef<(() => void) | null>(null)
  const orchGenRef = useRef(0)  // incremented on clearOrchestrator to discard stale SSE events
  const draftSessionIdRef = useRef<string | null>(null)
  const stopRequestedRef = useRef(false)
  const streamAccumulatedRef = useRef('')
  const streamingUserContentRef = useRef('')
  const activeSession = getActiveSession()

  // ── Load sessions and models on mount ──
  useEffect(() => {
    loadSessions()
    loadModels()
    loadProfile()
  }, [loadSessions, loadModels, loadProfile])

  // ── Health check interval ──
  useEffect(() => {
    async function tick() {
      const h = await checkHealth()
      setHealth(h)
    }
    tick()
    const id = setInterval(tick, HEALTH_INTERVAL)
    return () => clearInterval(id)
  }, [setHealth])

  // ── Close dropdowns on outside click ──
  useEffect(() => {
    function handleClick(e: MouseEvent) {
      const target = e.target as Node
      if (modelRef.current && !modelRef.current.contains(target)) {
        setModelOpen(false)
      }
      if (profileRef.current && !profileRef.current.contains(target)) {
        setProfileOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  // ── Orchestrator SSE: connect when user sends a message ──
  const connectOrchestratorSSE = useCallback((sessionId: string) => {
    const username = auth.username
    if (!username || !sessionId) return

    // Disconnect any existing SSE
    if (orchCleanupRef.current) {
      orchCleanupRef.current()
      orchCleanupRef.current = null
    }

    clearOrchestrator()
    const gen = ++orchGenRef.current  // capture current generation

    const cleanup = connectOrchestratorEvents(
      username,
      sessionId,
      (event) => {
        // Discard events from a previous orchestrator session
        if (orchGenRef.current !== gen) return
        setOrchestratorEvent(event)
      },
    )
    orchCleanupRef.current = cleanup
  }, [auth.username, setOrchestratorEvent, clearOrchestrator])

  // Cleanup SSE on session change
  useEffect(() => {
    return () => {
      if (orchCleanupRef.current) {
        orchCleanupRef.current()
        orchCleanupRef.current = null
      }
      clearOrchestrator()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSessionId])

  // ── Scroll to bottom on new messages ──
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [activeSession?.messages])

  // ── Load messages when switching sessions ──
  const handleSelectSession = useCallback(async (id: string) => {
    draftSessionIdRef.current = null
    setActiveSession(id)
    await loadSessionMessages(id)
  }, [setActiveSession, loadSessionMessages])

  function handleNewSession() {
    const id = useChatStore.getState().createSession()
    draftSessionIdRef.current = id
    setInput('')
  }

  async function handleSend(text?: string) {
    const content = (text ?? input).trim()
    if (!content || streaming) return

    const currentState = useChatStore.getState()
    let sessionId = draftSessionIdRef.current || currentState.activeSessionId
    const sessionExists = sessionId ? currentState.sessions.some((sess) => sess.id === sessionId) : false
    if (!sessionId || !sessionExists) {
      sessionId = useChatStore.getState().createSession()
      draftSessionIdRef.current = sessionId
    }

    const userMsg: Message = { id: uuidv4(), role: 'user', content, timestamp: Date.now() }
    addMessage(sessionId, userMsg)
    setInput('')
    if (textareaRef.current) textareaRef.current.style.height = 'auto'

    const assistantMsg: Message = { id: uuidv4(), role: 'assistant', content: '', timestamp: Date.now(), streaming: true }
    addMessage(sessionId, assistantMsg)
    setStreaming(true)
    streamingSessionRef.current = sessionId
    draftSessionIdRef.current = sessionId
    stopRequestedRef.current = false
    streamAccumulatedRef.current = ''
    streamingUserContentRef.current = content

    // Connect orchestrator SSE for multi-agent visualisation
    connectOrchestratorSSE(sessionId)

    let accumulated = ''
    const displayedAssistantContent = () => {
      if (!sessionId) return ''
      const sess = useChatStore.getState().sessions.find((s) => s.id === sessionId)
      const msg = [...(sess?.messages ?? [])].reverse().find((m) => m.role === 'assistant')
      return msg?.content ?? ''
    }

    await streamChat(
      auth.username!,
      sessionId,
      [{ role: 'user', content }],
      (chunk) => {
        accumulated += chunk
        streamAccumulatedRef.current = accumulated
        updateLastMessage(sessionId!, accumulated, true)
      },
      () => {
        const stopped = stopRequestedRef.current
        const preserved = accumulated || streamAccumulatedRef.current || displayedAssistantContent()
        updateLastMessage(sessionId!, preserved, false, stopped ? true : undefined)
        setStreaming(false)
        void loadSessionMessages(sessionId!)
        streamingSessionRef.current = null
        draftSessionIdRef.current = null
        stopRequestedRef.current = false
        streamAccumulatedRef.current = ''
        streamingUserContentRef.current = ''
      },
      (err) => {
        const stopped = stopRequestedRef.current
        const preserved = accumulated || streamAccumulatedRef.current || displayedAssistantContent()
        updateLastMessage(sessionId!, stopped ? preserved : `**错误**: ${err}`, false, stopped ? true : undefined)
        setStreaming(false)
        void loadSessionMessages(sessionId!)
        streamingSessionRef.current = null
        draftSessionIdRef.current = null
        stopRequestedRef.current = false
        streamAccumulatedRef.current = ''
        streamingUserContentRef.current = ''
      },
      activeModel || undefined,
      (ev) => {
        applyToolEvent(sessionId!, ev)
      },
    )
  }

  async function handleStop() {
    const sessionId = streamingSessionRef.current || useChatStore.getState().activeSessionId
    if (!sessionId || !auth.username) return
    stopRequestedRef.current = true
    const sess = useChatStore.getState().sessions.find((s) => s.id === sessionId)
    const currentAssistant = [...(sess?.messages ?? [])].reverse().find((m) => m.role === 'assistant')?.content ?? ''
    const assistantContent = streamAccumulatedRef.current || currentAssistant
    updateLastMessage(sessionId, assistantContent, false, true)
    await cancelChatCompletion(auth.username, sessionId)
    setStreaming(false)
    await loadSessionMessages(sessionId)
    streamingSessionRef.current = null
    draftSessionIdRef.current = null
  }

  function handleAskReply(text: string) {
    handleSend(text)
  }

  function handleKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }

  function handleTextareaInput() {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = Math.min(el.scrollHeight, 160) + 'px'
  }

  const healthOk = health.status === 'ok' || health.status === 'healthy'

  const activeModelLabel = useMemo(() => {
    if (!activeModel) return '默认模型'
    const m = models.find((m) => m.id === activeModel)
    return m ? (m.ownedBy ? `${m.id} (${m.ownedBy})` : m.id) : activeModel
  }, [activeModel, models])

  return (
    <div className={styles.root}>
      {/* Header */}
      <header className={styles.header}>
        <div className={styles.logo} onClick={() => navigate('/chat')} style={{ cursor: 'pointer' }}>
          <div className={styles.logoIcon}>
            <img src={logoUrl} width={40} height={40} alt="logo" />
          </div>
          <span className={styles.logoText}>AiOpsClaw</span>
        </div>
        <div className={styles.headerSep} />

        {/* Model selector */}
        <div className={styles.modelWrapper} ref={modelRef}>
          <button
            className={`${styles.headerBadge} ${styles.modelBtn}`}
            onClick={() => setModelOpen(!modelOpen)}
            disabled={models.length === 0}
            title="选择诊断模型"
          >
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
              <rect x="3" y="4" width="10" height="9" rx="2" stroke="currentColor" strokeWidth="1.3"/>
              <path d="M8 4V2M6 2h4" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round"/>
              <circle cx="6.5" cy="8" r="0.9" fill="currentColor"/>
              <circle cx="9.5" cy="8" r="0.9" fill="currentColor"/>
              <path d="M6.5 11h3" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round"/>
              <path d="M1.5 8.5v-1M14.5 8.5v-1" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round"/>
            </svg>
            <span className={styles.modelLabel}>{activeModelLabel}</span>
            <svg width="10" height="10" viewBox="0 0 10 10" fill="none">
              <path d="M2.5 3.5l2.5 2.5 2.5-2.5" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round"/>
            </svg>
          </button>
          {modelOpen && (
            <div className={styles.modelDropdown}>
              {models.length === 0 ? (
                <div className={styles.modelEmpty}>暂无可用模型</div>
              ) : (
                models.map((m: ModelInfo) => (
                  <button
                    key={m.id}
                    className={`${styles.modelOption} ${m.id === activeModel ? styles.modelOptionActive : ''}`}
                    onClick={() => { setActiveModel(m.id); setModelOpen(false) }}
                  >
                    <span className={styles.modelOptionId}>{m.id}</span>
                    {m.ownedBy && <span className={styles.modelOptionOwner}>{m.ownedBy}</span>}
                    {m.id === activeModel && (
                      <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
                        <path d="M4 8l3 3 5-6" stroke="#1890ff" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/>
                      </svg>
                    )}
                  </button>
                ))
              )}
            </div>
          )}
        </div>

        <ThemeToggle />

        <button className={styles.logoutBtn} onClick={() => navigate('/aiops')} title="AIOps 工作台">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M2 12.5V4a1 1 0 011-1h10a1 1 0 011 1v8.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round"/>
            <path d="M4 10l2.2-2.2 1.6 1.6L11.5 5.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round"/>
            <path d="M1.5 13h13" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round"/>
          </svg>
          AIOps 工作台
        </button>

        <button
          className={`${styles.headerBadge} ${styles.orchBtn} ${orchNodes.length > 0 ? styles.orchActive : ''}`}
          onClick={toggleOrchestratorPanel}
          title="诊断编排面板"
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <rect x="1" y="1" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.3"/>
            <rect x="9" y="1" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.3"/>
            <rect x="1" y="9" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.3"/>
            <rect x="9" y="9" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.3"/>
          </svg>
          <span>诊断编排</span>
          {orchActive && <span className={styles.orchLiveDot} />}
        </button>

        {auth.username && (
          <div className={styles.profileWrapper} ref={profileRef}>
            <button
              className={`${styles.headerBadge} ${styles.profileBtn}`}
              onClick={() => setProfileOpen(prev => !prev)}
            >
              <div className={styles.avatar}>{(profile?.display_name || profile?.user_id || auth.username)!.slice(0, 1).toUpperCase()}</div>
              <span className={styles.profileName}>{profile?.display_name || profile?.user_id || auth.username}</span>
              <svg width="10" height="10" viewBox="0 0 10 10" fill="none" style={{ marginLeft: 2 }}>
                <path d="M2.5 3.5l2.5 2.5 2.5-2.5" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round"/>
              </svg>
            </button>
            {profileOpen && profile && (
              <div className={styles.profileDropdown}>
                {/* User info section */}
                <div className={styles.profileSection}>
                  <div className={styles.profileUserInfo}>
                    <div className={styles.avatarLarge}>{(profile.display_name || profile.user_id).slice(0, 1).toUpperCase()}</div>
                    <div>
                      <div className={styles.profileNameBold}>{profile.display_name || profile.user_id}</div>
                      <div className={styles.profileUserId}>{profile.user_id}</div>
                    </div>
                    <span className={`${styles.statusChip} ${profile.status === 'active' ? styles.statusActive : styles.statusInactive}`}>
                      {profile.status === 'active' ? '在线' : '停用'}
                    </span>
                  </div>
                </div>
                {/* Tools section */}
                {profile.tools.length > 0 && (
                  <div className={styles.profileSection}>
                    <div className={styles.profileSectionLabel}>
                      <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
                        <path d="M13 5.5L8 2 3 5.5v5L8 14l5-3.5v-5z" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round"/>
                      </svg>
                      工具 · {profile.tools.length}
                    </div>
                    <div className={styles.tagList}>
                      {profile.tools.map((t) => (
                        <span key={t} className={styles.tag}>{t}</span>
                      ))}
                    </div>
                  </div>
                )}
                {/* Skills section */}
                {profile.skills.length > 0 && (
                  <div className={styles.profileSection}>
                    <div className={styles.profileSectionLabel}>
                      <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
                        <path d="M8 1l2 4h4l-3 3 1 4-4-2-4 2 1-4-3-3h4z" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round"/>
                      </svg>
                      技能 · {profile.skills.length}
                    </div>
                    <div className={styles.tagList}>
                      {profile.skills.map((s) => (
                        <span key={s} className={styles.tag}>{s}</span>
                      ))}
                    </div>
                  </div>
                )}
                {/* Admin link */}
                {profile.is_admin && (
                  <div className={styles.profileSection}>
                    <button
                      className={styles.adminLink}
                      onClick={() => { setProfileOpen(false); navigate('/admin') }}
                    >
                      <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
                        <path d="M8 1l2 4h4l-3 3 1 4-4-2-4 2 1-4-3-3h4z" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" fill="currentColor"/>
                      </svg>
                      管理后台
                    </button>
                  </div>
                )}
              </div>
            )}
            {profileOpen && !profile && (
              <div className={styles.profileDropdown}>
                <div className={styles.profileEmpty}>正在加载用户信息...</div>
              </div>
            )}
          </div>
        )}

        <button className={styles.logoutBtn} onClick={() => navigate('/files')} title="工作区管理">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M2 4a1 1 0 011-1h3.5l1.5 1.5H13a1 1 0 011 1v7a1 1 0 01-1 1H3a1 1 0 01-1-1V4z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round"/>
          </svg>
          工作区
        </button>

        <button className={styles.logoutBtn} onClick={() => { logout(); navigate('/login', { replace: true }) }}>
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M6 2H3a1 1 0 00-1 1v10a1 1 0 001 1h3M11 11l3-3-3-3M14 8H6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          退出
        </button>
      </header>

      <div className={`${styles.body} ${orchPanelOpen ? styles.withPanel : ''}`}>
        {/* Sidebar */}
        <aside className={styles.sidebar}>
          <div className={styles.sidebarTop}>
            <button className={styles.newBtn} onClick={handleNewSession}>
              <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
                <path d="M8 3v10M3 8h10" stroke="currentColor" strokeWidth="2" strokeLinecap="round"/>
              </svg>
              新建诊断
            </button>
          </div>
          <div className={styles.sidebarLabel}>诊断会话</div>
          <div className={styles.sessionList}>
            {sessions.length === 0 && (
              <div className={styles.emptyState}>暂无诊断会话<br/>点击上方新建</div>
            )}
            {sessions.map((sess) => (
              <div
                key={sess.id}
                className={`${styles.sessionItem} ${sess.id === activeSessionId ? styles.active : ''}`}
                onClick={() => handleSelectSession(sess.id)}
              >
                <div className={styles.sessionIcon}>
                  <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                    <path d="M2 3h12v8a1 1 0 01-1 1H3a1 1 0 01-1-1V3z" stroke="currentColor" strokeWidth="1.3"/>
                    <path d="M5 13l1.5 2M11 13l-1.5 2" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round"/>
                  </svg>
                </div>
                <div className={styles.sessionInfo}>
                  <div className={styles.sessionTitle}>{sess.title}</div>
                  <div className={styles.sessionTime}>{format(sess.updatedAt, 'MM-dd HH:mm')}</div>
                </div>
                <button
                  className={styles.deleteBtn}
                  onClick={(e) => { e.stopPropagation(); deleteSession(sess.id) }}
                  title="删除会话"
                >
                  <svg width="13" height="13" viewBox="0 0 16 16" fill="none">
                    <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
                  </svg>
                </button>
              </div>
            ))}
          </div>

          {/* Health indicator (sidebar footer) */}
          <div
            className={styles.sidebarFooter}
            title={`Service: ${healthOk ? 'connected' : 'disconnected'}`}
          >
            <span className={`${styles.dot} ${healthOk ? '' : styles.error}`} />
            <span>{healthOk ? '后端在线' : '后端离线'}</span>
          </div>
        </aside>

        {/* Chat area */}
        <main className={styles.chatArea}>
          <div className={styles.chatBg} />
          <div key={activeSession?.id ?? 'empty'} className={styles.messages}>
            {!activeSession || activeSession.messages.length === 0 ? (
              <div className={styles.welcomeWrap}>
                <div className={styles.welcomeIcon}>
                  <img src={logoUrl} width={72} height={72} alt="logo" />
                </div>
                <h2 className={styles.welcomeTitle}>AiOpsClaw 就绪</h2>
                <p className={styles.welcomeSub}>
                  面向告警、日志、指标、变更和拓扑的智能运维助手。给我一个故障现象或 incident id，我会先收集证据，再给出归因判断。
                </p>
                <div className={styles.suggestions}>
                  {SUGGESTIONS.map((s) => (
                    <button key={s} className={styles.suggestion} onClick={() => handleSend(s)}>{s}</button>
                  ))}
                </div>
              </div>
            ) : (
              activeSession.messages.map((msg: Message, index: number) => (
                <MessageBubble key={`${activeSession.id}-${index}-${msg.id}`} message={msg} onAskReply={handleAskReply} />
              ))
            )}
            <div ref={messagesEndRef} />
          </div>

          {/* Input */}
          <div className={styles.inputArea}>
            <div className={styles.inputWrap}>
              <textarea
                ref={textareaRef}
                className={styles.textarea}
                placeholder="描述告警、服务异常或需要排查的时间窗口..."
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={handleKeyDown}
                onInput={handleTextareaInput}
                rows={1}
                disabled={streaming}
              />
              <button
                className={styles.sendBtn}
                onClick={() => streaming ? handleStop() : handleSend()}
                disabled={!streaming && !input.trim()}
                title={streaming ? '停止' : '发送'}
              >
                {streaming ? (
                  <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
                    <rect x="4" y="4" width="8" height="8" rx="1" fill="currentColor" opacity="0.7"/>
                  </svg>
                ) : (
                  <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
                    <path d="M2 14L14 8 2 2v4.5l8 1.5-8 1.5V14z" fill="currentColor"/>
                  </svg>
                )}
              </button>
            </div>
            <p className={styles.inputHint}>AI 会优先使用只读工具收集证据；执行高风险操作前应人工确认。</p>
          </div>
        </main>
        <OrchestratorPanel />
      </div>
    </div>
  )
}
