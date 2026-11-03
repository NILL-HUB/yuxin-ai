// 工作项（WorkItem）用户侧 API：待人处理、恢复、取消。
import { type BaseResponse } from '@/shared/models/base'
import { get, post } from '@/shared/utils/request'

export type WorkItemState =
  | 'queued'
  | 'running'
  | 'idle'
  | 'waiting_person'
  | 'review'
  | 'blocked'
  | 'failed'
  | 'done'
  | 'cancelled'

export interface WorkItemMandate {
  id: string
  strength: string
  scope: string
  policy_version: string
  matched_rules: string[]
  consequence: string
  tool_name: string
  expires_at: string
  revoked_at: string
}

export interface WorkItemEvent {
  event_type: string
  from_state: string
  to_state: string
  reason: string
  actor_type: string
  created_at: string
}

export interface WorkItem {
  id: string
  kind: string
  ref_id: string
  title: string
  summary: string
  state: WorkItemState
  state_reason: string
  priority: 'low' | 'normal' | 'high'
  conversation_id: string
  message_id: string
  assignment: Record<string, unknown>
  last_report: Record<string, unknown>
  resumable: boolean
  resume_kind: string
  mandate: WorkItemMandate | null
  events: WorkItemEvent[]
  created_at: string
  updated_at: string
  ended_at: string
}

export interface WorkItemListResponse {
  items: WorkItem[]
  total: number
  page: number
  page_size: number
}

export const listWorkItems = (params: {
  state?: 'all' | 'needs_person' | WorkItemState
  page?: number
  page_size?: number
}) => get<BaseResponse<WorkItemListResponse>>('/work-items', { params })

export const getWorkItemsNeedsPersonCount = () =>
  get<BaseResponse<{ count: number }>>('/work-items/needs-person/count')

export const resumeWorkItem = (id: string) =>
  post<BaseResponse<Record<string, unknown>>>(`/work-items/${id}/resume`)

export const cancelWorkItem = (id: string, reason = '') =>
  post<BaseResponse<Record<string, unknown>>>(`/work-items/${id}/cancel`, {
    body: { reason },
  })
