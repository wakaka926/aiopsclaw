import { ConflictInfo } from '../types/orchestrator'
import styles from './ConflictPanel.module.css'

interface Props {
  conflicts: ConflictInfo[]
}

const ACTION_LABELS: Record<string, string> = {
  merged: '已合并',
  arbitrated: '已仲裁',
  conflict: '待验证',
}

const ACTION_COLORS: Record<string, string> = {
  merged: '#22c55e',
  arbitrated: '#f59e0b',
  conflict: '#ef4444',
}

export default function ConflictPanel({ conflicts }: Props) {
  if (conflicts.length === 0) {
    return <div className={styles.empty}>暂无冲突记录</div>
  }

  return (
    <div className={styles.list}>
      {[...conflicts].reverse().map((c, i) => {
        const actionColor = ACTION_COLORS[c.decision_action] || '#666'
        return (
          <div key={c.conflict_id || i} className={styles.card}>
            <div className={styles.cardHeader}>
              <span
                className={styles.actionTag}
                style={{
                  background: `${actionColor}22`,
                  color: actionColor,
                  borderColor: `${actionColor}44`,
                }}
              >
                {ACTION_LABELS[c.decision_action] || c.decision_action}
              </span>
              {c.verification_task && (
                <span className={styles.verifyBadge}>验证中</span>
              )}
            </div>
            <div className={styles.detail}>{c.detail}</div>
            {c.verification_task && (
              <div className={styles.verifyTask}>
                <span className={styles.verifyLabel}>验证任务:</span>
                <span>{c.verification_task}</span>
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}
