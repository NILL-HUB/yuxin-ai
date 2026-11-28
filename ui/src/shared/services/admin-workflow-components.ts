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

export interface WorkflowVersionStat {
  version: number
  calls: number
  success_rate: number
}

export interface WorkflowErrorStat {
  error_code: string
  count: number
}

export interface WorkflowVersionItem {
  id: string
  version: number
  summary: string
  review_status: string
  is_current_published: boolean
  created_at: string | null
}

export interface WorkflowContractDiff {
  added_inputs: string[]
  removed_inputs: string[]
  added_outputs: string[]
  removed_outputs: string[]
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
  /** 最近一次调用时间（naive UTC ISO，全历史，不受 days 窗口限制）；从未调用为 null。 */
  last_called_at: string | null
  /** 近 N 天每日调用数与成功数，与 catalog.trend_dates 一一对应（空日补 0）。 */
  daily_calls: number[]
  daily_success: number[]
  /** 近 N 天按版本的使用分布（按版本号升序）。 */
  version_stats: WorkflowVersionStat[]
  /** 近 N 天失败构成（错误码 → 次数，降序，最多 5 条）。 */
  error_stats: WorkflowErrorStat[]
  /** 版本历史（全历史，最近 8 个版本）。 */
  versions: WorkflowVersionItem[]
  pending_versions: WorkflowPendingVersion[]
}

export interface WorkflowPendingVersion {
  id: string
  version: number
  summary: string
  created_at: string | null
  /** 待审版本相对当前线上契约的字段变化。 */
  contract_diff: WorkflowContractDiff
}

export interface WorkflowComponentCatalog {
  days: number
  /** 近 N 天趋势的日期标签（MM-DD），与每个 item 的 daily_calls 对齐。 */
  trend_dates: string[]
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
