// 工作流组件目录（降为组件层后的管理面）：契约 + 近 N 天调用统计。
import type { BaseResponse } from '@/shared/models/base'
import { get, post } from '@/shared/utils/request'

export interface WorkflowContractField {
  name: string
  type: string
  required?: boolean
  description?: string
}

export interface WorkflowComponentContract {
  inputs: WorkflowContractField[]
  outputs: WorkflowContractField[]
  error_codes: string[]
}

export interface WorkflowComponentItem {
  id: string
  name: string
  tool_name: string
  status: string
  description: string
  is_system: boolean
  contract: WorkflowComponentContract
  calls: number
  success: number
  success_rate: number
  avg_latency_ms: number
  pending_versions: WorkflowPendingVersion[]
}

export interface WorkflowPendingVersion {
  id: string
  version: number
  summary: string
  created_at: string | null
}

export interface WorkflowComponentCatalog {
  days: number
  items: WorkflowComponentItem[]
  totals: { components: number; published: number; calls: number }
}

export const listWorkflowComponents = (days = 30) =>
  get<BaseResponse<WorkflowComponentCatalog>>('/admin/workflows/components', {
    params: { days },
  })

export const approveWorkflowVersion = (
  workflowId: string,
  versionId: string,
  comment = '',
) =>
  post<BaseResponse<unknown>>(
    `/admin/workflows/${workflowId}/versions/${versionId}/approve`,
    { body: { comment } },
  )

export const rejectWorkflowVersion = (
  workflowId: string,
  versionId: string,
  comment = '',
) =>
  post<BaseResponse<unknown>>(
    `/admin/workflows/${workflowId}/versions/${versionId}/reject`,
    { body: { comment } },
  )
