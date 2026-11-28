import { get } from '@/shared/utils/request'
import { type BaseResponse } from '@/shared/models/base'

export interface AuditLog {
  id: string
  admin_user_id?: string
  admin_user_name?: string
  account_id?: string
  account_name?: string
  action: string
  /** 后端唯一权威中文标签（新增动作无需改前端） */
  action_label?: string
  resource_type?: string
  resource_label?: string
  resource_id?: string
  resource_name?: string
  ip?: string
  user_agent?: string
  before_data?: Record<string, unknown>
  after_data?: Record<string, unknown>
  created_at: number
}

export type AuditLogPaginator = {
  total_page: number
  total_record: number
  current_page: number
  page_size: number
}

export type AuditLogListData = {
  list: AuditLog[]
  paginator: AuditLogPaginator
}

export type ListAuditLogsParams = {
  action?: string
  resource_type?: string
  admin_user_id?: string
  start_time?: number
  end_time?: number
  current_page?: number
  page_size?: number
}

export const listAuditLogs = (params?: ListAuditLogsParams) =>
  get<BaseResponse<AuditLogListData>>('/admin/audit-logs', { params })

export type AuditLogOverviewParams = {
  action?: string
  resource_type?: string
  start_time?: number
  end_time?: number
}

export type AuditLogDistributionItem = {
  name: string
  count: number
  /** 后端生成的中文标签；缺失时前端语义字典兜底 */
  label?: string
}

export type AuditLogOverviewData = {
  total: number
  by_action: AuditLogDistributionItem[]
  by_resource_type: AuditLogDistributionItem[]
  trend: Array<{ timestamp: number; count: number }>
  top_admins: AuditLogDistributionItem[]
}

export const getAuditLogOverview = (params?: AuditLogOverviewParams) =>
  get<BaseResponse<AuditLogOverviewData>>('/admin/audit-logs/overview', { params })
