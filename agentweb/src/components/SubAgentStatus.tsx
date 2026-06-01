import { SubagentStatus as SubagentStatusType } from '../types/orchestrator'
import styles from './SubAgentStatus.module.css'

interface Props {
  subagents: SubagentStatusType[]
}

const STATUS_COLORS: Record<string, string> = {
  running: '#1890ff',
  completed: '#22c55e',
  error: '#ef4444',
  cancelled: '#6b7280',
}

const STATUS_LABELS: Record<string, string> = {
  running: '运行中',
  completed: '已完成',
  error: '失败',
  cancelled: '已取消',
}

export default function SubAgentStatus({ subagents }: Props) {
  if (subagents.length === 0) {
    return <div className={styles.empty}>暂无子代理活动</div>
  }

  return (
    <div className={styles.list}>
      {subagents.map((agent) => (
        <div key={agent.agent_id} className={styles.agent}>
          <div className={styles.agentHeader}>
            <div
              className={styles.avatar}
              style={{ background: STATUS_COLORS[agent.status] || '#666' }}
            >
              {(agent.name || agent.agent_id).slice(0, 1).toUpperCase()}
            </div>
            <div className={styles.agentInfo}>
              <span className={styles.agentName}>{agent.name || agent.agent_id}</span>
              <span className={styles.agentId}>{agent.agent_id}</span>
            </div>
            <span
              className={styles.statusTag}
              style={{
                background: `${STATUS_COLORS[agent.status] || '#666'}22`,
                color: STATUS_COLORS[agent.status] || '#666',
                borderColor: `${STATUS_COLORS[agent.status] || '#666'}44`,
              }}
            >
              {STATUS_LABELS[agent.status] || agent.status}
            </span>
          </div>
          {agent.status === 'running' && agent.current_tool && (
            <div className={styles.toolInfo}>
              <span className={styles.toolLabel}>当前工具:</span>
              <span className={styles.toolName}>{agent.current_tool}</span>
              <span className={styles.spinner} />
            </div>
          )}
          {agent.error && (
            <div className={styles.errorInfo}>{agent.error}</div>
          )}
          {agent.duration_ms != null && (
            <div className={styles.duration}>
              {(agent.duration_ms / 1000).toFixed(1)}s
            </div>
          )}
        </div>
      ))}
    </div>
  )
}
