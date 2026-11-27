import { get, post } from '@/shared/utils/request'

/** 外部工具目录（只读索引，安装由获取提案审批触发） */
export const listToolCatalog = (params?: Record<string, unknown>) =>
  get<any>('/admin/tool-catalog', { params })
export const getToolCatalogStats = () => get<any>('/admin/tool-catalog/stats')
export const syncToolCatalog = (maxPages?: number) =>
  post<any>('/admin/tool-catalog/sync', {
    body: typeof maxPages === 'number' && maxPages > 0 ? { max_pages: maxPages } : {},
  })
export const setToolCatalogStatus = (id: string, status: string) =>
  post<any>(`/admin/tool-catalog/${id}/status`, { body: { status } })

/** 能力缺口簇 */
export const listCapabilityGaps = (params?: Record<string, unknown>) =>
  get<any>('/admin/capability-gaps', { params })

/** 工具获取提案（PC 自进化审批页与移动端收件箱共用同一后端接口） */
export interface ToolAcquisitionCandidate {
  source?: string
  action?: string
  title?: string
  external_id?: string
}

export interface ToolProposal {
  id: string
  status: string
  gap_key: string
  gap_descriptor: string
  approval_tier: string
  risk_level: string
  decision_reason: string
  selected_candidate: ToolAcquisitionCandidate
  observation_until: number | null
  observation_result: string
  rollback_reason: string
  created_at: number | null
}

export const listToolProposals = (params?: Record<string, unknown>) =>
  get<any>('/admin/tool-proposals', { params })
export const getToolProposalStats = () => get<any>('/admin/tool-proposals/stats')
export const approveToolProposal = (id: string) =>
  post<any>(`/admin/tool-proposals/${id}/approve`, { body: {} })
export const rejectToolProposal = (id: string, reason = '') =>
  post<any>(`/admin/tool-proposals/${id}/reject`, { body: { reason } })
export const rollbackToolProposal = (id: string, reason = 'manual') =>
  post<any>(`/admin/tool-proposals/${id}/rollback`, { body: { reason } })

/** 生命周期淘汰（记录 / 手动扫描 / 当前阈值只读） */
export const listToolLifecycleRecords = (params?: Record<string, unknown>) =>
  get<any>('/admin/tool-lifecycle/records', { params })
export const triggerToolLifecycleSweep = (dryRun?: boolean) =>
  post<any>('/admin/tool-lifecycle/sweep', {
    body: typeof dryRun === 'boolean' ? { dry_run: dryRun } : {},
  })
export const getToolLifecycleConfig = () => get<any>('/admin/tool-lifecycle/config')
