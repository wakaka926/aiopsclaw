/** Orchestrator-related types for multi-agent visualization. */

export type TaskStatus = 'pending' | 'in_progress' | 'done' | 'failed' | 'cancelled'
export type NodeType = 'auto_task' | 'human_gate' | 'conditional'

export interface TaskNode {
  id: string
  instruction: string
  node_type: NodeType
  status: TaskStatus
  depends_on: string[]
  soft_depends_on: string[]
  assigned_to?: string
  result_summary?: string
  error?: string
  priority: number
  estimated_cost: number
}

export interface SubagentStatus {
  agent_id: string
  name: string
  status: 'running' | 'completed' | 'error' | 'cancelled'
  current_tool?: string
  error?: string
  started_at?: number
  duration_ms?: number
}

export interface ConflictInfo {
  conflict_id?: string
  level?: number
  topic?: string
  decision_action: string
  detail: string
  verification_task?: string
  statements?: { source: string; content: string }[]
  resolution?: string
}

export interface HumanGateInfo {
  gate_id: string
  reason: string
  goal_summary: string
  options: string[]
}

export interface OrchestratorEvent {
  type: 'task_tree_updated' | 'subagent_status' | 'conflict_detected' | 'human_gate' | 'orchestrator_completed'
  data: Record<string, unknown>
}

export type OrchestratorTab = 'tree' | 'agents' | 'conflicts'
