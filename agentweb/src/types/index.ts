export interface ToolCallState {
  callId: string
  name: string
  status: 'running' | 'done' | 'error' | 'ask'
  error?: string
  startedAt: number
  arguments?: Record<string, unknown>
  question?: string
  options?: string[]
}

export interface Message {
  id: string
  role: 'user' | 'assistant'
  content: string
  timestamp: number
  streaming?: boolean
  stopped?: boolean
  toolCalls?: ToolCallState[]
}

export interface Session {
  id: string
  title: string
  messages: Message[]
  createdAt: number
  updatedAt: number
}

export interface AuthState {
  token: string | null
  username: string | null
}

export interface ModelInfo {
  id: string
  object: string
  created: number
  ownedBy: string
}

export interface HealthStatus {
  status: string
  timestamp?: string
}

export interface UserProfile {
  user_id: string
  display_name: string | null
  status: string
  is_admin?: boolean
  tools: string[]
  skills: string[]
}

// ── Admin types ──

export interface AdminUser {
  user_id: string
  display_name: string | null
  status: 'active' | 'disabled'
  is_admin: boolean
  created_at: string
  updated_at: string
}

export interface AdminUserDetail extends AdminUser {
  identities: { channel: string; external_id: string }[]
  sessions: string[]
  tool_permissions: { tool_name: string; effect: 'allow' | 'deny' }[]
  skill_permissions: { skill_name: string; enabled: boolean }[]
}

export interface SystemTool {
  name: string
  description: string
}

export interface SystemSkill {
  name: string
  description: string
}
