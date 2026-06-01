import { useChatStore } from '../store'
import { OrchestratorTab } from '../types/orchestrator'
import TaskTreeDAG from './TaskTreeDAG'
import SubAgentStatus from './SubAgentStatus'
import ConflictPanel from './ConflictPanel'
import styles from './OrchestratorPanel.module.css'

const TABS: { key: OrchestratorTab; label: string }[] = [
  { key: 'tree', label: '任务树' },
  { key: 'agents', label: '子代理' },
  { key: 'conflicts', label: '冲突' },
]

export default function OrchestratorPanel() {
  const {
    orchNodes, orchSubagents, orchConflicts,
    orchActive, orchProgress, orchSummary,
    orchPanelOpen, orchActiveTab,
    toggleOrchestratorPanel, setOrchestratorTab,
  } = useChatStore()

  if (!orchPanelOpen) return null

  const progressPct = Math.round(orchProgress * 100)

  return (
    <div className={styles.panel}>
      {/* Header */}
      <div className={styles.header}>
        <div className={styles.headerLeft}>
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <rect x="1" y="1" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.3"/>
            <rect x="9" y="1" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.3"/>
            <rect x="1" y="9" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.3"/>
            <rect x="9" y="9" width="6" height="6" rx="1.5" stroke="currentColor" strokeWidth="1.3"/>
          </svg>
          <span className={styles.title}>Multi-Agents</span>
          {orchActive && <span className={styles.liveDot} />}
        </div>
        <button className={styles.closeBtn} onClick={toggleOrchestratorPanel} title="关闭面板">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
            <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/>
          </svg>
        </button>
      </div>

      {/* Progress bar */}
      {orchNodes.length > 0 && (
        <div className={styles.progressWrap}>
          <div className={styles.progressBar}>
            <div
              className={styles.progressFill}
              style={{ width: `${progressPct}%` }}
            />
          </div>
          <span className={styles.progressText}>
            {orchNodes.filter((n) => n.status === 'done' || n.status === 'failed' || n.status === 'cancelled').length}/{orchNodes.length}
            {' '}({progressPct}%)
          </span>
        </div>
      )}

      {/* Tabs */}
      <div className={styles.tabBar}>
        {TABS.map((tab) => {
          const count = tab.key === 'tree' ? orchNodes.length
            : tab.key === 'agents' ? orchSubagents.length
            : orchConflicts.length
          return (
            <button
              key={tab.key}
              className={`${styles.tab} ${orchActiveTab === tab.key ? styles.tabActive : ''}`}
              onClick={() => setOrchestratorTab(tab.key)}
            >
              {tab.label}
              {count > 0 && <span className={styles.tabBadge}>{count}</span>}
            </button>
          )
        })}
      </div>

      {/* Content */}
      <div className={styles.content}>
        {orchActiveTab === 'tree' && <TaskTreeDAG nodes={orchNodes} />}
        {orchActiveTab === 'agents' && <SubAgentStatus subagents={orchSubagents} />}
        {orchActiveTab === 'conflicts' && <ConflictPanel conflicts={orchConflicts} />}
      </div>

      {/* Summary footer */}
      {orchSummary && (
        <div className={styles.footer}>
          <div className={styles.footerLabel}>最终摘要</div>
          <p className={styles.footerText}>{orchSummary}</p>
        </div>
      )}
    </div>
  )
}
