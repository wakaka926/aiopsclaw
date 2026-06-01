import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { FileManager } from '@cubone/react-file-manager'
import '@cubone/react-file-manager/dist/style.css'

import { useChatStore } from '../store'
import ThemeToggle from '../components/ThemeToggle'
import logoUrl from '../icons/logo.svg'
import {
  CuboneFile,
  copyPath,
  deletePath,
  downloadFile,
  listTree,
  mkdir,
  readFile,
  renamePath,
  toBackendPath,
  uploadUrl,
  writeFile,
} from '../utils/filesApi'
import styles from './FilesPage.module.css'

const TEXT_EXTS = new Set([
  'txt', 'md', 'markdown', 'rst', 'log',
  'py', 'pyi', 'js', 'jsx', 'ts', 'tsx',
  'json', 'jsonl', 'yaml', 'yml', 'toml', 'ini', 'cfg', 'env',
  'html', 'htm', 'css', 'scss', 'sass', 'less',
  'sh', 'bash', 'zsh', 'fish',
  'c', 'h', 'cpp', 'hpp', 'cc', 'java', 'go', 'rs', 'rb', 'php',
  'sql', 'xml', 'svg', 'csv', 'tsv',
])

function isTextlike(name: string): boolean {
  const idx = name.lastIndexOf('.')
  if (idx < 0) return true // no extension: try as text
  return TEXT_EXTS.has(name.slice(idx + 1).toLowerCase())
}

interface EditorState {
  path: string // cubone-style "/foo/bar.txt"
  name: string
  content: string
  dirty: boolean
  saving: boolean
  error: string | null
}

export default function FilesPage() {
  const username = useChatStore((s) => s.auth.username)
  const profile = useChatStore((s) => s.profile)
  const logout = useChatStore((s) => s.logout)
  const loadProfile = useChatStore((s) => s.loadProfile)
  const navigate = useNavigate()

  const [files, setFiles] = useState<CuboneFile[]>([])
  const [loading, setLoading] = useState(false)
  const [editor, setEditor] = useState<EditorState | null>(null)
  const [banner, setBanner] = useState<{ kind: 'error' | 'info'; text: string } | null>(null)
  const [profileOpen, setProfileOpen] = useState(false)
  const profileRef = React.useRef<HTMLDivElement>(null)

  const refresh = useCallback(async () => {
    if (!username) return
    setLoading(true)
    try {
      const tree = await listTree(username)
      setFiles(tree)
    } catch (e) {
      setBanner({ kind: 'error', text: `加载文件失败：${(e as Error).message}` })
    } finally {
      setLoading(false)
    }
  }, [username])

  useEffect(() => {
    refresh()
  }, [refresh])

  useEffect(() => {
    loadProfile()
  }, [loadProfile])

  // Close dropdown on outside click
  useEffect(() => {
    function handleClick(e: MouseEvent) {
      if (profileRef.current && !profileRef.current.contains(e.target as Node)) {
        setProfileOpen(false)
      }
    }
    document.addEventListener('mousedown', handleClick)
    return () => document.removeEventListener('mousedown', handleClick)
  }, [])

  // Clear banner after a few seconds.
  useEffect(() => {
    if (!banner) return
    const t = setTimeout(() => setBanner(null), 4000)
    return () => clearTimeout(t)
  }, [banner])

  const onCreateFolder = useCallback(
    async (name: string, parentFolder: CuboneFile | null) => {
      if (!username) return
      const parent = parentFolder?.path ? toBackendPath(parentFolder.path) : ''
      const target = parent ? `${parent}/${name}` : name
      try {
        await mkdir(username, target)
        await refresh()
      } catch (e) {
        setBanner({ kind: 'error', text: `新建目录失败：${(e as Error).message}` })
      }
    },
    [username, refresh],
  )

  const onRename = useCallback(
    async (file: CuboneFile, newName: string) => {
      if (!username) return
      try {
        await renamePath(username, toBackendPath(file.path), newName)
        await refresh()
      } catch (e) {
        setBanner({ kind: 'error', text: `重命名失败：${(e as Error).message}` })
      }
    },
    [username, refresh],
  )

  const onDelete = useCallback(
    async (targets: CuboneFile[]) => {
      if (!username || targets.length === 0) return
      try {
        for (const t of targets) {
          await deletePath(username, toBackendPath(t.path), true)
        }
        await refresh()
      } catch (e) {
        setBanner({ kind: 'error', text: `删除失败：${(e as Error).message}` })
      }
    },
    [username, refresh],
  )

  const onDownload = useCallback(
    async (targets: CuboneFile[]) => {
      if (!username) return
      for (const t of targets) {
        if (t.isDirectory) continue
        try {
          await downloadFile(username, toBackendPath(t.path), t.name)
        } catch (e) {
          setBanner({ kind: 'error', text: `下载失败：${(e as Error).message}` })
        }
      }
    },
    [username],
  )

  const onPaste = useCallback(
    async (
      sources: CuboneFile[],
      destination: CuboneFile,
      operationType: 'copy' | 'move',
    ) => {
      if (!username) return
      const destBase = destination.path ? toBackendPath(destination.path) : ''
      try {
        for (const src of sources) {
          const srcBack = toBackendPath(src.path)
          const dstBack = destBase ? `${destBase}/${src.name}` : src.name
          if (operationType === 'copy') {
            await copyPath(username, srcBack, dstBack)
          } else {
            // move = rename across dirs
            await renamePath(username, srcBack, src.name).catch(async () => {
              // fallback: copy + delete
              await copyPath(username, srcBack, dstBack)
              await deletePath(username, srcBack, true)
            })
            // Above renamePath with only newName keeps same dir; for cross-dir
            // moves, prefer copy+delete explicitly:
            if (!dstBack.startsWith(srcBack.split('/').slice(0, -1).join('/'))) {
              await copyPath(username, srcBack, dstBack).catch(() => {})
              await deletePath(username, srcBack, true).catch(() => {})
            }
          }
        }
        await refresh()
      } catch (e) {
        setBanner({ kind: 'error', text: `操作失败：${(e as Error).message}` })
      }
    },
    [username, refresh],
  )

  const onFileOpen = useCallback(
    async (file: CuboneFile) => {
      if (!username || file.isDirectory) return
      if (!isTextlike(file.name)) {
        setBanner({ kind: 'info', text: '非文本文件，请使用下载查看。' })
        return
      }
      try {
        const r = await readFile(username, toBackendPath(file.path))
        if (r.encoding !== 'utf-8') {
          setBanner({ kind: 'info', text: '该文件不是 UTF-8 文本，无法在线编辑。' })
          return
        }
        setEditor({
          path: file.path,
          name: file.name,
          content: r.content,
          dirty: false,
          saving: false,
          error: null,
        })
      } catch (e) {
        setBanner({ kind: 'error', text: `打开失败：${(e as Error).message}` })
      }
    },
    [username],
  )

  const saveEditor = useCallback(async () => {
    if (!username || !editor) return
    setEditor((e) => (e ? { ...e, saving: true, error: null } : e))
    try {
      await writeFile(username, toBackendPath(editor.path), editor.content, 'utf-8')
      setEditor((e) => (e ? { ...e, saving: false, dirty: false } : e))
      setBanner({ kind: 'info', text: '已保存' })
      // refresh size/mtime in the tree
      refresh()
    } catch (e) {
      setEditor((s) => (s ? { ...s, saving: false, error: (e as Error).message } : s))
    }
  }, [username, editor, refresh])

  const closeEditor = useCallback(() => {
    if (editor?.dirty && !confirm('有未保存的修改，确定放弃？')) return
    setEditor(null)
  }, [editor])

  // Handle Ctrl/Cmd+S inside the editor textarea.
  const onEditorKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
        e.preventDefault()
        saveEditor()
      }
    },
    [saveEditor],
  )

  const uploadConfig = useMemo(
    () => ({
      url: uploadUrl,
      method: 'POST' as const,
      headers: { Authorization: `Bearer ${username}` },
    }),
    [username],
  )

  // Tell backend which directory to upload into.
  const onFileUploading = useCallback(
    (_file: CuboneFile, parentFolder: CuboneFile | null) => {
      const target = parentFolder?.path ? toBackendPath(parentFolder.path) : ''
      return { path: target }
    },
    [],
  )

  const onFileUploaded = useCallback(() => {
    // cubone fires once per successful upload; refresh to pick up the new entry.
    refresh()
  }, [refresh])

  if (!username) {
    return null
  }

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div className={styles.logo} onClick={() => navigate('/chat')} style={{ cursor: 'pointer' }}>
          <div className={styles.logoIcon}>
            <img src={logoUrl} width={40} height={40} alt="logo" />
          </div>
          <span className={styles.logoText}>AiOpsClaw</span>
        </div>

        <div className={styles.crumb}>
          <span className={styles.crumbIcon}>
            <svg width="11" height="11" viewBox="0 0 16 16" fill="none">
              <path d="M8 2l5 3v6l-5 3-5-3V5l5-3z" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round"/>
            </svg>
          </span>
          工作区
        </div>

        <div className={styles.headerSep} />

        <button className={styles.iconBtn} onClick={refresh} title="刷新" disabled={loading}>
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M2 8a6 6 0 1010.5-4M12.5 2v3h-3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
        </button>

        <ThemeToggle />

        <button className={styles.ghostBtn} onClick={() => navigate('/chat')}>
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M2 4h12M2 8h12M2 12h8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
          </svg>
          聊天
        </button>

        <div className={styles.profileWrapper} ref={profileRef}>
          <button
            className={`${styles.headerBadge} ${styles.profileBtn}`}
            onClick={() => setProfileOpen(!profileOpen)}
          >
            <div className={styles.avatar}>{(profile?.display_name || profile?.user_id || username)!.slice(0, 1).toUpperCase()}</div>
            <span className={styles.profileName}>{profile?.display_name || profile?.user_id || username}</span>
            <svg width="10" height="10" viewBox="0 0 10 10" fill="none" style={{ marginLeft: 2 }}>
              <path d="M2.5 3.5l2.5 2.5 2.5-2.5" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round"/>
            </svg>
          </button>
          {profileOpen && profile && (
            <div className={styles.profileDropdown}>
              <div className={styles.profileSection}>
                <div className={styles.profileUserInfo}>
                  <div className={styles.avatarLarge}>{(profile.display_name || profile.user_id).slice(0, 1).toUpperCase()}</div>
                  <div>
                    <div className={styles.profileNameBold}>{profile.display_name || profile.user_id}</div>
                    <div className={styles.profileUserId}>{profile.user_id}</div>
                  </div>
                  <span className={`${styles.statusChip} ${profile.status === 'active' ? styles.statusActive : styles.statusInactive}`}>
                    {profile.status === 'active' ? '● 活跃' : '● 离线'}
                  </span>
                </div>
              </div>
              {profile.tools.length > 0 && (
                <div className={styles.profileSection}>
                  <div className={styles.profileSectionLabel}>
                    <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
                      <path d="M13 5.5L8 2 3 5.5v5L8 14l5-3.5v-5z" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round"/>
                    </svg>
                    可用工具 · {profile.tools.length}
                  </div>
                  <div className={styles.tagList}>
                    {profile.tools.map((t) => (
                      <span key={t} className={styles.tag}>{t}</span>
                    ))}
                  </div>
                </div>
              )}
              {profile.skills.length > 0 && (
                <div className={styles.profileSection}>
                  <div className={styles.profileSectionLabel}>
                    <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
                      <path d="M8 1l2 4h4l-3 3 1 4-4-2-4 2 1-4-3-3h4z" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round"/>
                    </svg>
                    可用技能 · {profile.skills.length}
                  </div>
                  <div className={styles.tagList}>
                    {profile.skills.map((s) => (
                      <span key={s} className={styles.tag}>{s}</span>
                    ))}
                  </div>
                </div>
              )}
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
              <div className={styles.profileEmpty}>正在加载用户信息…</div>
            </div>
          )}
        </div>

        <button className={styles.ghostBtn} onClick={() => { logout(); navigate('/login', { replace: true }) }}>
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M6 2H3a1 1 0 00-1 1v10a1 1 0 001 1h3M11 11l3-3-3-3M14 8H6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
          退出
        </button>
      </header>

      {banner && (
        <div className={`${styles.banner} ${banner.kind === 'error' ? styles.bannerErr : styles.bannerInfo}`}>
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            {banner.kind === 'error' ? (
              <path d="M8 5v3M8 11h.01M2 8a6 6 0 1012 0 6 6 0 00-12 0z" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
            ) : (
              <path d="M8 7v4M8 5h.01M2 8a6 6 0 1012 0 6 6 0 00-12 0z" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
            )}
          </svg>
          {banner.text}
        </div>
      )}

      <div className={styles.fmWrap}>
        <div className={styles.fmCard}>
          <FileManager
            files={files}
            isLoading={loading}
            fileUploadConfig={uploadConfig}
            onFileUploading={onFileUploading}
            onFileUploaded={onFileUploaded}
            onCreateFolder={onCreateFolder}
            onRename={onRename}
            onDelete={onDelete}
            onDownload={onDownload}
            onPaste={onPaste}
            onFileOpen={onFileOpen}
            onRefresh={refresh}
            onError={(err) => setBanner({ kind: 'error', text: err.message || '操作失败' })}
            enableFilePreview={false}
            height="100%"
            layout="list"
            language="zh-CN"
            primaryColor="#0066ff"
            fontFamily="Inter, system-ui, sans-serif"
          />
        </div>
      </div>

      {editor && (
        <div className={styles.editorOverlay} onClick={closeEditor}>
          <div className={styles.editor} onClick={(e) => e.stopPropagation()}>
            <div className={styles.editorHeader}>
              <span className={styles.editorIcon}>
                <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                  <path d="M3 2h7l3 3v9a1 1 0 01-1 1H3a1 1 0 01-1-1V3a1 1 0 011-1z" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round"/>
                  <path d="M10 2v3h3" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round"/>
                </svg>
              </span>
              <span className={styles.editorPath}>{editor.path}</span>
              {editor.dirty && <span className={styles.dirtyDot}>●</span>}
              <div className={styles.editorActions}>
                <button
                  className={styles.saveBtn}
                  disabled={editor.saving || !editor.dirty}
                  onClick={saveEditor}
                >
                  <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
                    <path d="M3 2h8l2 2v10a1 1 0 01-1 1H3a1 1 0 01-1-1V3a1 1 0 011-1z" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round"/>
                    <path d="M5 2v4h6V2" stroke="currentColor" strokeWidth="1.4"/>
                  </svg>
                  {editor.saving ? '保存中' : '保存 (Ctrl+S)'}
                </button>
                <button className={styles.closeBtn} onClick={closeEditor}>关闭</button>
              </div>
            </div>
            {editor.error && <div className={styles.editorError}>{editor.error}</div>}
            <textarea
              className={styles.editorArea}
              value={editor.content}
              onChange={(e) =>
                setEditor((s) => (s ? { ...s, content: e.target.value, dirty: true } : s))
              }
              onKeyDown={onEditorKeyDown}
              spellCheck={false}
              autoFocus
            />
          </div>
        </div>
      )}
    </div>
  )
}
