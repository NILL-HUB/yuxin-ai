// 管理员 Agent 工作台 BFF API。
// 端点契约见 api/app/http/admin_workspace_routes.py。
import { get, post } from '@/shared/utils/request'

type Envelope<T = unknown> = { code: string; message: string; data: T }

export type WorkItemType =
  | 'agent_draft'
  | 'failed_run'
  | 'agent_proposal'
  | 'tool_proposal'
  | 'workflow_version'

export interface WorkspaceRun {
  id: string
  agent_id: string
  agent_name: string
  trigger: 'chat' | 'invoke' | 'schedule' | string
  status: 'running' | 'success' | 'failed' | 'drafted' | string
  started_at: number | null
  finished_at: number | null
  duration_ms: number
  tokens: number
  conversation_id: string
  schedule_run_id: string
  error_code: string
  error_message: string
  summary: Record<string, unknown>
}

export interface WorkspaceWorkItem {
  id: string
  type: WorkItemType | string
  title: string
  summary: string
  risk: 'low' | 'medium' | 'high' | string
  status: string
  agent_id: string
  created_at: number | null
  resolved_at?: number | null
  source_type: string
  source_id: string
  is_live: boolean
  payload: Record<string, unknown>
}

export interface WorkspaceOverview {
  agents: { total: number; enabled: number; active_24h: number }
  inbox: { pending: number; by_type: Record<string, number> }
  runs: {
    total: number
    success: number
    failed: number
    drafted: number
    running: number
    avg_duration_ms: number
    tokens: number
  }
  recent_runs: WorkspaceRun[]
  schedules: { total: number; enabled: number; upcoming: number; failed_last_run: number }
}

export async function getWorkspaceOverview(): Promise<WorkspaceOverview> {
  const res = await get<Envelope<WorkspaceOverview>>('/admin/workspace/overview')
  return res.data
}

export async function listWorkspaceInbox(params: {
  type?: string
  status?: string
  limit?: number
  offset?: number
} = {}): Promise<WorkspaceWorkItem[]> {
  const search = new URLSearchParams()
  if (params.type) search.set('type', params.type)
  if (params.status) search.set('status', params.status)
  if (params.limit != null) search.set('limit', String(params.limit))
  if (params.offset != null) search.set('offset', String(params.offset))
  const suffix = search.toString() ? `?${search.toString()}` : ''
  const res = await get<Envelope<{ items: WorkspaceWorkItem[] }>>(`/admin/workspace/inbox${suffix}`)
  return res.data.items || []
}

export async function getWorkspaceInboxCounts(): Promise<{ counts: Record<string, number>; total: number }> {
  const res = await get<Envelope<{ counts: Record<string, number>; total: number }>>(
    '/admin/workspace/inbox/counts',
  )
  return res.data
}

export async function resolveWorkspaceItem(payload: {
  type: string
  id: string
  action: 'approve' | 'reject' | 'dismiss'
  reason?: string
}): Promise<Record<string, unknown>> {
  const res = await post<Envelope<Record<string, unknown>>>('/admin/workspace/inbox/resolve', {
    body: payload,
  })
  return res.data
}

export async function listWorkspaceRuns(params: {
  agent_id?: string
  trigger?: string
  status?: string
  limit?: number
  offset?: number
} = {}): Promise<WorkspaceRun[]> {
  const search = new URLSearchParams()
  for (const key of ['agent_id', 'trigger', 'status'] as const) {
    const value = params[key]
    if (value) search.set(key, value)
  }
  if (params.limit != null) search.set('limit', String(params.limit))
  if (params.offset != null) search.set('offset', String(params.offset))
  const suffix = search.toString() ? `?${search.toString()}` : ''
  const res = await get<Envelope<{ items: WorkspaceRun[] }>>(`/admin/workspace/runs${suffix}`)
  return res.data.items || []
}
