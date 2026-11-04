import { get, post } from '@/shared/utils/request'

/** 外部工具目录（只读索引，安装由获取提案审批触发） */
export const listToolCatalog = (params?: Record<string, unknown>) =>
  get<any>('/admin/tool-catalog', { params })
export const getToolCatalogStats = () => get<any>('/admin/tool-catalog/stats')
export const syncToolCatalog = (maxPages = 200) =>
  post<any>('/admin/tool-catalog/sync', { body: { max_pages: maxPages } })
export const setToolCatalogStatus = (id: string, status: string) =>
  post<any>(`/admin/tool-catalog/${id}/status`, { body: { status } })

/** 能力缺口簇 */
export const listCapabilityGaps = (params?: Record<string, unknown>) =>
  get<any>('/admin/capability-gaps', { params })

/** 工具获取提案 */
export const listToolProposals = (params?: Record<string, unknown>) =>
  get<any>('/admin/tool-proposals', { params })
export const getToolProposalStats = () => get<any>('/admin/tool-proposals/stats')
export const getToolProposal = (id: string) => get<any>(`/admin/tool-proposals/${id}`)
export const createToolProposal = (data: Record<string, unknown>) =>
  post<any>('/admin/tool-proposals', { body: data })
export const approveToolProposal = (id: string) =>
  post<any>(`/admin/tool-proposals/${id}/approve`)
export const rejectToolProposal = (id: string, reason = '') =>
  post<any>(`/admin/tool-proposals/${id}/reject`, { body: { reason } })
export const rollbackToolProposal = (id: string, reason = 'manual') =>
  post<any>(`/admin/tool-proposals/${id}/rollback`, { body: { reason } })
