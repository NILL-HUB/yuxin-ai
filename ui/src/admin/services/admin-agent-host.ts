import { get, post, patch, del } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'

/** 一台专用工作机（承载会员常驻工作区的云服务器） */
export interface AgentHostItem {
  id: string
  name: string
  endpoint: string
  region: string
  /** token 只回显「已配置」，明文永不下发 */
  has_token: boolean
  max_containers: number
  container_count: number
  status: 'healthy' | 'draining' | 'offline'
  enabled: boolean
  last_heartbeat_at: string | null
  workspaces: Record<string, number>
  utilization: number
}

export interface AgentHostStats {
  total: number
  healthy: number
  offline: number
  draining: number
  max_containers: number
  container_count: number
  workspaces: number
}

/** 一个会员的常驻工作区 */
export interface AgentWorkspaceItem {
  id: string
  account_id: string
  account_email: string
  account_name: string
  status: 'provisioning' | 'running' | 'stopped' | 'error' | 'destroyed'
  host_id: string
  host_name: string
  container_name: string
  vcpu: number
  mem_mb: number
  disk_gb: number
  last_active_at: string | null
  last_error: string
  created_at: string | null
}

// 注意：`request` resolve 的是**整个** {code, message, data}（不是 data），
// 调用方必须取 `.data`。2026-12-10 实测：这里按 data 声明类型会让页面永远空态。
export const listAgentHosts = () =>
  get<BaseResponse<{ items: AgentHostItem[]; stats: AgentHostStats }>>(
    '/admin/agent-hosts',
  )

export const createAgentHost = (body: {
  name?: string
  endpoint: string
  region?: string
  auth_token: string
  max_containers?: number
  enabled?: boolean
}) => post<BaseResponse<{ id: string }>>('/admin/agent-hosts', { body })

export const updateAgentHost = (
  id: string,
  body: Partial<{
    name: string
    region: string
    max_containers: number
    enabled: boolean
    status: 'healthy' | 'draining' | 'offline'
    auth_token: string
  }>,
) => patch<BaseResponse<{ id: string }>>(`/admin/agent-hosts/${id}`, { body })

export const deleteAgentHost = (id: string) =>
  del<BaseResponse<{ deleted: boolean }>>(`/admin/agent-hosts/${id}`)

export const probeAgentHost = (id: string) =>
  post<BaseResponse<Record<string, unknown>>>(`/admin/agent-hosts/${id}/probe`)

export const probeAllAgentHosts = () =>
  post<BaseResponse<Record<string, unknown>>>('/admin/agent-hosts/probe-all')

export const listAgentWorkspaces = (params: {
  current_page?: number
  page_size?: number
  status?: string
  keyword?: string
}) =>
  get<
    BaseResponse<{
      list: AgentWorkspaceItem[]
      pagination: {
        current_page: number
        page_size: number
        total: number
        total_pages: number
      }
    }>
  >('/admin/agent-workspaces', { params })

export const stopAgentWorkspace = (id: string) =>
  post<BaseResponse<{ id: string; status: string }>>(`/admin/agent-workspaces/${id}/stop`)

export const destroyAgentWorkspace = (id: string, purgeVolume = false) =>
  post<BaseResponse<{ id: string; status: string }>>(`/admin/agent-workspaces/${id}/destroy`, {
    body: { purge_volume: purgeVolume },
  })
