import { useEffect, useRef, useState, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import { useChatStore } from '../store'
import ThemeToggle from '../components/ThemeToggle'
import {
  adminListUsers, adminCreateUser, adminGetUser, adminPatchUser, adminDisableUser,
  adminListAllTools, adminListAllSkills,
  adminPutToolPermission, adminDeleteToolPermission,
  adminPutSkillPermission, adminDeleteSkillPermission,
} from '../utils/api'
import type { AdminUser, AdminUserDetail, SystemTool, SystemSkill } from '../types/index'
import styles from './AdminPage.module.css'
import logoUrl from '../icons/logo.svg'

type StatusFilter = 'all' | 'active' | 'disabled'

export default function AdminPage() {
  const navigate = useNavigate()
  const { auth, profile, logout } = useChatStore()

  const [users, setUsers] = useState<AdminUser[]>([])
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Create user dialog
  const [showCreate, setShowCreate] = useState(false)
  const [createId, setCreateId] = useState('')
  const [createName, setCreateName] = useState('')
  const [createLoading, setCreateLoading] = useState(false)
  const [createError, setCreateError] = useState<string | null>(null)

  // User detail drawer
  const [selectedUser, setSelectedUser] = useState<AdminUserDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [systemTools, setSystemTools] = useState<SystemTool[]>([])
  const [systemSkills, setSystemSkills] = useState<SystemSkill[]>([])

  // Permission editing state
  const [permBusy, setPermBusy] = useState(false)

  const username = auth.username!

  const loadUsers = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const filter = statusFilter === 'all' ? undefined : statusFilter
      const data = await adminListUsers(username, filter)
      setUsers(data)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [username, statusFilter])

  useEffect(() => { loadUsers() }, [loadUsers])

  useEffect(() => {
    adminListAllTools(username).then(setSystemTools).catch(() => {})
    adminListAllSkills(username).then(setSystemSkills).catch(() => {})
  }, [username])

  async function openDetail(userId: string) {
    setDetailLoading(true)
    setSelectedUser(null)
    try {
      const detail = await adminGetUser(username, userId)
      setSelectedUser(detail)
    } finally {
      setDetailLoading(false)
    }
  }

  async function handlePatch(userId: string, patch: { status?: string; display_name?: string; is_admin?: boolean }) {
    try {
      const updated = await adminPatchUser(username, userId, patch)
      setUsers(prev => prev.map(u => u.user_id === userId ? { ...u, ...updated } : u))
      if (selectedUser?.user_id === userId) {
        setSelectedUser(prev => prev ? { ...prev, ...updated } : prev)
      }
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e))
    }
  }

  async function handleDisable(userId: string) {
    if (!confirm(`确认禁用用户 ${userId}？`)) return
    try {
      await adminDisableUser(username, userId)
      setUsers(prev => prev.map(u => u.user_id === userId ? { ...u, status: 'disabled' } : u))
      if (selectedUser?.user_id === userId) {
        setSelectedUser(prev => prev ? { ...prev, status: 'disabled' } : prev)
      }
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e))
    }
  }

  async function handleCreate() {
    if (!createId.trim()) { setCreateError('user_id 不能为空'); return }
    setCreateLoading(true)
    setCreateError(null)
    try {
      await adminCreateUser(username, createId.trim(), createName.trim() || undefined)
      setShowCreate(false)
      setCreateId('')
      setCreateName('')
      loadUsers()
    } catch (e) {
      setCreateError(e instanceof Error ? e.message : String(e))
    } finally {
      setCreateLoading(false)
    }
  }

  // ── Tool permission handlers ──
  async function handleToolPermission(toolName: string, effect: 'allow' | 'deny' | null) {
    if (!selectedUser) return
    setPermBusy(true)
    try {
      if (effect === null) {
        await adminDeleteToolPermission(username, selectedUser.user_id, toolName)
        setSelectedUser(prev => prev ? {
          ...prev,
          tool_permissions: prev.tool_permissions.filter(p => p.tool_name !== toolName),
        } : prev)
      } else {
        await adminPutToolPermission(username, selectedUser.user_id, toolName, effect)
        setSelectedUser(prev => {
          if (!prev) return prev
          const existing = prev.tool_permissions.find(p => p.tool_name === toolName)
          const tool_permissions = existing
            ? prev.tool_permissions.map(p => p.tool_name === toolName ? { ...p, effect } : p)
            : [...prev.tool_permissions, { tool_name: toolName, effect }]
          return { ...prev, tool_permissions }
        })
      }
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e))
    } finally {
      setPermBusy(false)
    }
  }

  // ── Skill permission handlers ──
  async function handleSkillPermission(skillName: string, enabled: boolean | null) {
    if (!selectedUser) return
    setPermBusy(true)
    try {
      if (enabled === null) {
        await adminDeleteSkillPermission(username, selectedUser.user_id, skillName)
        setSelectedUser(prev => prev ? {
          ...prev,
          skill_permissions: prev.skill_permissions.filter(p => p.skill_name !== skillName),
        } : prev)
      } else {
        await adminPutSkillPermission(username, selectedUser.user_id, skillName, enabled)
        setSelectedUser(prev => {
          if (!prev) return prev
          const existing = prev.skill_permissions.find(p => p.skill_name === skillName)
          const skill_permissions = existing
            ? prev.skill_permissions.map(p => p.skill_name === skillName ? { ...p, enabled } : p)
            : [...prev.skill_permissions, { skill_name: skillName, enabled }]
          return { ...prev, skill_permissions }
        })
      }
    } catch (e) {
      alert(e instanceof Error ? e.message : String(e))
    } finally {
      setPermBusy(false)
    }
  }

  const drawerRef = useRef<HTMLDivElement>(null)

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
        <span className={styles.pageTitle}>运维管理后台</span>
        <div className={styles.headerSep} />
        <ThemeToggle />
        <button className={styles.navBtn} onClick={() => navigate('/chat')}>
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M2 3h12v8a1 1 0 01-1 1H3a1 1 0 01-1-1V3z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round"/>
            <path d="M5 13l1.5 2M11 13l-1.5 2" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round"/>
          </svg>
          对话
        </button>
        <button className={styles.navBtn} onClick={() => { logout(); navigate('/login', { replace: true }) }}>
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M6 2H3a1 1 0 00-1 1v10a1 1 0 001 1h3M11 11l3-3-3-3M14 8H6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          退出
        </button>
      </header>

      <div className={styles.body}>
        {/* Main panel */}
        <div className={styles.main}>
          {/* Toolbar */}
          <div className={styles.toolbar}>
            <div className={styles.filterGroup}>
              {(['all', 'active', 'disabled'] as StatusFilter[]).map(f => (
                <button
                  key={f}
                  className={`${styles.filterBtn} ${statusFilter === f ? styles.filterActive : ''}`}
                  onClick={() => setStatusFilter(f)}
                >
                  {f === 'all' ? '全部' : f === 'active' ? '活跃' : '已禁用'}
                </button>
              ))}
            </div>
            <div className={styles.toolbarRight}>
              <button className={styles.refreshBtn} onClick={loadUsers} disabled={loading} title="刷新">
                <svg width="14" height="14" viewBox="0 0 16 16" fill="none" style={{ transform: loading ? 'rotate(360deg)' : undefined, transition: 'transform 0.5s' }}>
                  <path d="M13.5 8A5.5 5.5 0 112.5 5.5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
                  <path d="M2.5 2v3.5H6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
                </svg>
              </button>
              <button className={styles.createBtn} onClick={() => setShowCreate(true)}>
                <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                  <path d="M8 3v10M3 8h10" stroke="currentColor" strokeWidth="2" strokeLinecap="round"/>
                </svg>
                新建用户
              </button>
            </div>
          </div>

          {error && <div className={styles.errorBanner}>{error}</div>}

          {/* User table */}
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>用户 ID</th>
                  <th>显示名</th>
                  <th>状态</th>
                  <th>管理员</th>
                  <th>创建时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {loading && users.length === 0 && (
                  <tr><td colSpan={6} className={styles.loadingCell}>加载中…</td></tr>
                )}
                {!loading && users.length === 0 && (
                  <tr><td colSpan={6} className={styles.emptyCell}>暂无用户</td></tr>
                )}
                {users.map(u => (
                  <tr key={u.user_id} className={styles.row} onClick={() => openDetail(u.user_id)}>
                    <td className={styles.cellId}>
                      <span className={styles.userId}>{u.user_id}</span>
                      {u.user_id === auth.username && <span className={styles.selfBadge}>我</span>}
                    </td>
                    <td className={styles.cellName}>{u.display_name || <span className={styles.muted}>—</span>}</td>
                    <td>
                      <span className={`${styles.statusChip} ${u.status === 'active' ? styles.statusActive : styles.statusDisabled}`}>
                        {u.status === 'active' ? '活跃' : '已禁用'}
                      </span>
                    </td>
                    <td>
                      {u.is_admin
                        ? <span className={styles.adminBadge}>管理员</span>
                        : <span className={styles.muted}>—</span>}
                    </td>
                    <td className={styles.muted}>{new Date(u.created_at).toLocaleDateString('zh-CN')}</td>
                    <td onClick={e => e.stopPropagation()}>
                      <div className={styles.actions}>
                        <button
                          className={styles.actionBtn}
                          title={u.status === 'active' ? '禁用' : '启用'}
                          onClick={() => handlePatch(u.user_id, { status: u.status === 'active' ? 'disabled' : 'active' })}
                        >
                          {u.status === 'active' ? (
                            <svg width="13" height="13" viewBox="0 0 16 16" fill="none">
                              <circle cx="8" cy="8" r="6" stroke="currentColor" strokeWidth="1.4"/>
                              <path d="M6 8h4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
                            </svg>
                          ) : (
                            <svg width="13" height="13" viewBox="0 0 16 16" fill="none">
                              <circle cx="8" cy="8" r="6" stroke="currentColor" strokeWidth="1.4"/>
                              <path d="M6 8l2 2 3-3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
                            </svg>
                          )}
                        </button>
                        <button
                          className={styles.actionBtn}
                          title={u.is_admin ? '撤销管理员' : '设为管理员'}
                          onClick={() => handlePatch(u.user_id, { is_admin: !u.is_admin })}
                        >
                          <svg width="13" height="13" viewBox="0 0 16 16" fill="none">
                            <path d="M8 1l2 4h4l-3 3 1 4-4-2-4 2 1-4-3-3h4z" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" fill={u.is_admin ? 'currentColor' : 'none'}/>
                          </svg>
                        </button>
                        <button
                          className={`${styles.actionBtn} ${styles.actionDanger}`}
                          title="禁用用户"
                          onClick={() => handleDisable(u.user_id)}
                          disabled={u.status === 'disabled'}
                        >
                          <svg width="13" height="13" viewBox="0 0 16 16" fill="none">
                            <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
                          </svg>
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {/* Detail drawer */}
        {(selectedUser || detailLoading) && (
          <div className={styles.drawer} ref={drawerRef}>
            <div className={styles.drawerHeader}>
              <span className={styles.drawerTitle}>
                {detailLoading ? '加载中…' : selectedUser?.user_id}
              </span>
              <button className={styles.drawerClose} onClick={() => setSelectedUser(null)}>
                <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                  <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
                </svg>
              </button>
            </div>

            {selectedUser && (
              <div className={styles.drawerBody}>
                {/* Basic info */}
                <section className={styles.drawerSection}>
                  <div className={styles.drawerSectionTitle}>基本信息</div>
                  <div className={styles.infoGrid}>
                    <span className={styles.infoLabel}>用户 ID</span>
                    <span className={styles.infoValue}>{selectedUser.user_id}</span>
                    <span className={styles.infoLabel}>显示名</span>
                    <EditableField
                      value={selectedUser.display_name || ''}
                      placeholder="未设置"
                      onSave={v => handlePatch(selectedUser.user_id, { display_name: v })}
                    />
                    <span className={styles.infoLabel}>状态</span>
                    <span>
                      <span className={`${styles.statusChip} ${selectedUser.status === 'active' ? styles.statusActive : styles.statusDisabled}`}>
                        {selectedUser.status === 'active' ? '活跃' : '已禁用'}
                      </span>
                    </span>
                    <span className={styles.infoLabel}>管理员</span>
                    <span>
                      <label className={styles.toggle}>
                        <input
                          type="checkbox"
                          checked={selectedUser.is_admin}
                          onChange={e => handlePatch(selectedUser.user_id, { is_admin: e.target.checked })}
                        />
                        <span className={styles.toggleSlider} />
                      </label>
                    </span>
                    <span className={styles.infoLabel}>创建时间</span>
                    <span className={styles.infoValue}>{new Date(selectedUser.created_at).toLocaleString('zh-CN')}</span>
                  </div>
                </section>

                {/* Identities */}
                {selectedUser.identities.length > 0 && (
                  <section className={styles.drawerSection}>
                    <div className={styles.drawerSectionTitle}>身份绑定 · {selectedUser.identities.length}</div>
                    <div className={styles.identityList}>
                      {selectedUser.identities.map((id, i) => (
                        <div key={i} className={styles.identityRow}>
                          <span className={styles.identityChannel}>{id.channel}</span>
                          <span className={styles.identityId}>{id.external_id}</span>
                        </div>
                      ))}
                    </div>
                  </section>
                )}

                {/* Sessions */}
                <section className={styles.drawerSection}>
                  <div className={styles.drawerSectionTitle}>会话数 · {selectedUser.sessions.length}</div>
                </section>

                {/* Tool permissions */}
                <section className={styles.drawerSection}>
                  <div className={styles.drawerSectionTitle}>工具权限</div>
                  <div className={styles.permList}>
                    {systemTools.map(tool => {
                      const perm = selectedUser.tool_permissions.find(p => p.tool_name === tool.name)
                      return (
                        <div key={tool.name} className={styles.permRow}>
                          <div className={styles.permInfo}>
                            <span className={styles.permName}>{tool.name}</span>
                            {tool.description && <span className={styles.permDesc}>{tool.description}</span>}
                          </div>
                          <div className={styles.permControls}>
                            <button
                              className={`${styles.permBtn} ${perm?.effect === 'allow' ? styles.permAllow : ''}`}
                              disabled={permBusy}
                              onClick={() => handleToolPermission(tool.name, perm?.effect === 'allow' ? null : 'allow')}
                              title="允许"
                            >允许</button>
                            <button
                              className={`${styles.permBtn} ${perm?.effect === 'deny' ? styles.permDeny : ''}`}
                              disabled={permBusy}
                              onClick={() => handleToolPermission(tool.name, perm?.effect === 'deny' ? null : 'deny')}
                              title="拒绝"
                            >拒绝</button>
                          </div>
                        </div>
                      )
                    })}
                    {systemTools.length === 0 && <span className={styles.muted}>暂无工具</span>}
                  </div>
                </section>

                {/* Context section switches */}
                <section className={styles.drawerSection}>
                  <div className={styles.drawerSectionTitle}>上下文模块</div>
                  <div className={styles.permList}>
                    {([
                      { key: 'soul',               label: 'Identity',         desc: 'Agent 人格定义' },
                      { key: 'user_profile',        label: 'User Profile',     desc: '用户画像' },
                      { key: 'agent_instructions',  label: 'Agent Instructions', desc: 'Agent 行为指令' },
                      { key: 'tools_guide',         label: 'Tools Guide',      desc: '工具使用说明' },
                      { key: 'long_term_memory',    label: 'Long-term Memory', desc: '长期记忆' },
                      { key: 'skills',              label: 'Skills',           desc: 'Skills 列表' },
                      { key: 'recent_history',      label: 'Recent History',   desc: '近期历史' },
                    ] as const).map(({ key, label, desc }) => {
                      const skillName = `context:${key}`
                      const perm = selectedUser.skill_permissions.find(p => p.skill_name === skillName)
                      const isEnabled = perm ? perm.enabled : true
                      return (
                        <div key={key} className={styles.permRow}>
                          <div className={styles.permInfo}>
                            <span className={styles.permName}>{label}</span>
                            <span className={styles.permDesc}>{desc}</span>
                          </div>
                          <div className={styles.permControls}>
                            <label className={styles.toggle}>
                              <input
                                type="checkbox"
                                checked={isEnabled}
                                disabled={permBusy}
                                onChange={e => handleSkillPermission(skillName, e.target.checked)}
                              />
                              <span className={styles.toggleSlider} />
                            </label>
                            {perm && (
                              <button
                                className={styles.resetBtn}
                                disabled={permBusy}
                                onClick={() => handleSkillPermission(skillName, null)}
                                title="恢复默认（开启）"
                              >重置</button>
                            )}
                          </div>
                        </div>
                      )
                    })}
                  </div>
                </section>

                {/* Skill permissions */}
                <section className={styles.drawerSection}>
                  <div className={styles.drawerSectionTitle}>技能权限</div>
                  <div className={styles.permList}>
                    {systemSkills.map(skill => {
                      const perm = selectedUser.skill_permissions.find(p => p.skill_name === skill.name)
                      // null = default (enabled), true = explicitly enabled, false = explicitly disabled
                      const isEnabled = perm ? perm.enabled : true
                      return (
                        <div key={skill.name} className={styles.permRow}>
                          <div className={styles.permInfo}>
                            <span className={styles.permName}>{skill.name}</span>
                            {skill.description && <span className={styles.permDesc}>{skill.description}</span>}
                          </div>
                          <div className={styles.permControls}>
                            <label className={styles.toggle}>
                              <input
                                type="checkbox"
                                checked={isEnabled}
                                disabled={permBusy}
                                onChange={e => handleSkillPermission(skill.name, e.target.checked)}
                              />
                              <span className={styles.toggleSlider} />
                            </label>
                            {perm && (
                              <button
                                className={styles.resetBtn}
                                disabled={permBusy}
                                onClick={() => handleSkillPermission(skill.name, null)}
                                title="恢复默认"
                              >重置</button>
                            )}
                          </div>
                        </div>
                      )
                    })}
                    {systemSkills.length === 0 && <span className={styles.muted}>暂无技能</span>}
                  </div>
                </section>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Create user dialog */}
      {showCreate && (
        <div className={styles.overlay} onClick={() => setShowCreate(false)}>
          <div className={styles.dialog} onClick={e => e.stopPropagation()}>
            <div className={styles.dialogHeader}>
              <span>新建用户</span>
              <button className={styles.drawerClose} onClick={() => setShowCreate(false)}>
                <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                  <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
                </svg>
              </button>
            </div>
            <div className={styles.dialogBody}>
              <label className={styles.fieldLabel}>用户 ID <span className={styles.required}>*</span></label>
              <input
                className={styles.fieldInput}
                value={createId}
                onChange={e => setCreateId(e.target.value)}
                placeholder="e.g. zhangsan"
                autoFocus
              />
              <label className={styles.fieldLabel}>显示名</label>
              <input
                className={styles.fieldInput}
                value={createName}
                onChange={e => setCreateName(e.target.value)}
                placeholder="可选"
              />
              {createError && <div className={styles.fieldError}>{createError}</div>}
            </div>
            <div className={styles.dialogFooter}>
              <button className={styles.cancelBtn} onClick={() => setShowCreate(false)}>取消</button>
              <button className={styles.submitBtn} onClick={handleCreate} disabled={createLoading}>
                {createLoading ? '创建中…' : '创建'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

// ── Inline editable field ──
function EditableField({ value, placeholder, onSave }: {
  value: string
  placeholder?: string
  onSave: (v: string) => void
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(value)
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => { if (editing) inputRef.current?.focus() }, [editing])

  function commit() {
    setEditing(false)
    if (draft !== value) onSave(draft)
  }

  if (editing) {
    return (
      <input
        ref={inputRef}
        className={styles.inlineInput}
        value={draft}
        onChange={e => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={e => { if (e.key === 'Enter') commit(); if (e.key === 'Escape') setEditing(false) }}
      />
    )
  }
  return (
    <span
      className={styles.editableValue}
      onClick={() => { setDraft(value); setEditing(true) }}
      title="点击编辑"
    >
      {value || <span className={styles.muted}>{placeholder}</span>}
      <svg width="11" height="11" viewBox="0 0 16 16" fill="none" style={{ marginLeft: 4, opacity: 0.5 }}>
        <path d="M11 2l3 3-9 9H2v-3L11 2z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round"/>
      </svg>
    </span>
  )
}
