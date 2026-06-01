import { useState, FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { useChatStore } from '../store'
import { loginWithAD, loginWithPassword } from '../utils/api'
import ThemeToggle from '../components/ThemeToggle'
import styles from './LoginPage.module.css'
import logoUrl from '../icons/logo.svg'

type LoginMode = 'ad' | 'password'

export default function LoginPage() {
  const navigate = useNavigate()
  const setAuth = useChatStore((s) => s.setAuth)
  const [mode, setMode] = useState<LoginMode>('ad')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  function switchMode(next: LoginMode) {
    setMode(next)
    setError('')
    setPassword('')
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    if (!username.trim() || !password.trim()) return
    setLoading(true)
    setError('')
    try {
      const name = mode === 'ad'
        ? await loginWithAD(username.trim(), password)
        : await loginWithPassword(username.trim(), password)
      setAuth({ token: name, username: name })
      navigate('/chat', { replace: true })
    } catch (err) {
      setError(err instanceof Error ? err.message : '登录失败，请重试')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className={styles.root}>
      <div className={styles.bg}>
        <div className={styles.grid} />
        <div className={styles.orb1} />
        <div className={styles.orb2} />
        <div className={styles.orb3} />
      </div>

      <div style={{ position: 'fixed', top: 20, right: 20, zIndex: 10 }}>
        <ThemeToggle />
      </div>

      <div className={styles.card}>
        <div className={styles.logo}>
          <div className={styles.logoIcon}>
            <img src={logoUrl} width={40} height={40} alt="logo" />
          </div>
          <span className={styles.logoText}>AiOpsClaw</span>
        </div>

        <h1 className={styles.title}>7x24 虚拟 SRE 工作台</h1>
        <p className={styles.subtitle}>告警接入、证据聚合、推理归因和受控处置，从这里开始。</p>

        <div className={styles.tabs}>
          <button
            type="button"
            className={`${styles.tab} ${mode === 'ad' ? styles.tabActive : ''}`}
            onClick={() => switchMode('ad')}
          >
            AD 登录
          </button>
          <button
            type="button"
            className={`${styles.tab} ${mode === 'password' ? styles.tabActive : ''}`}
            onClick={() => switchMode('password')}
          >
            本地账号
          </button>
        </div>

        <form className={styles.form} onSubmit={handleSubmit}>
          <div className={styles.field}>
            <label className={styles.label}>{mode === 'ad' ? '用户名' : 'User ID'}</label>
            <div className={styles.inputWrap}>
              <svg className={styles.inputIcon} width="16" height="16" viewBox="0 0 16 16" fill="none">
                <circle cx="8" cy="5" r="3" stroke="currentColor" strokeWidth="1.5"/>
                <path d="M2 14c0-3.314 2.686-6 6-6s6 2.686 6 6" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
              </svg>
              <input
                className={styles.input}
                type="text"
                placeholder={mode === 'ad' ? 'sAMAccountName' : 'user_id'}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                autoComplete="username"
                autoFocus
              />
            </div>
          </div>

          <div className={styles.field}>
            <label className={styles.label}>密码</label>
            <div className={styles.inputWrap}>
              <svg className={styles.inputIcon} width="16" height="16" viewBox="0 0 16 16" fill="none">
                <rect x="3" y="7" width="10" height="8" rx="1.5" stroke="currentColor" strokeWidth="1.5"/>
                <path d="M5 7V5a3 3 0 016 0v2" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
              </svg>
              <input
                className={styles.input}
                type="password"
                placeholder="••••••••"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password"
              />
            </div>
          </div>

          {error && <div className={styles.error}>{error}</div>}

          <button className={styles.btn} type="submit" disabled={loading}>
            {loading ? (
              <span className={styles.spinner} />
            ) : (
              <>
                <span>登录</span>
                <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
                  <path d="M3 8h10M9 4l4 4-4 4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
                </svg>
              </>
            )}
          </button>
        </form>

        <div className={styles.metrics}>
          <span>Intent</span>
          <span>Routing</span>
          <span>RCA</span>
        </div>
      </div>
    </div>
  )
}
