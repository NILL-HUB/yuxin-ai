import { del, get, post, request } from '@/shared/utils/request'
import type {
  CreateMcpProviderRequest,
  GetMcpCategoriesResponse,
  GetMcpProviderResponse,
  GetMcpProvidersWithPageRequest,
  GetMcpProvidersWithPageResponse,
  UpdateMcpProviderRequest,
} from '@/shared/models/mcp'
import type { BaseResponse } from '@/shared/models/base'

/**
 * 获取后台 MCP 分类列表（管理员视角）。
 */
export const getAdminMcpCategories = () => {
  return get<GetMcpCategoriesResponse>('/admin/mcp/categories')
}

/**
 * 获取后台 MCP Provider 分页列表，并解包接口返回的 data 字段。
 */
export const listAdminMcpProviders = async (
  params: GetMcpProvidersWithPageRequest,
): Promise<GetMcpProvidersWithPageResponse['data']> => {
  const response = await get<GetMcpProvidersWithPageResponse>('/admin/mcp', { params })
  return response.data
}

/**
 * 创建后台 MCP Provider。
 */
export const createAdminMcp = async (
  body: CreateMcpProviderRequest,
): Promise<GetMcpProviderResponse['data']> => {
  const response = await post<GetMcpProviderResponse>('/admin/mcp', { body })
  return response.data
}

/**
 * 获取后台 MCP Provider 详情（管理员视角，不校验账号归属）。
 * 返回结构与 mcp.ts 的 getMcpProvider 保持一致，便于复用模态框。
 */
export const getAdminMcp = (id: string) => {
  return get<GetMcpProviderResponse>(`/admin/mcp/${id}`)
}

/**
 * 更新后台 MCP Provider（管理员视角，不校验账号归属）。
 * 返回结构与 mcp.ts 的 updateMcpProvider 保持一致。
 */
export const updateAdminMcp = (id: string, body: UpdateMcpProviderRequest) => {
  return request<BaseResponse<Record<string, unknown>>>(`/admin/mcp/${id}`, {
    method: 'PATCH',
    body,
  })
}

/**
 * 重新生成后台 MCP Provider 图标（管理员视角，不校验账号归属）。
 * 返回结构与 mcp.ts 的 regenerateMcpIcon 保持一致。
 */
export const regenerateAdminMcpIcon = (id: string) => {
  return post<BaseResponse<{ icon: string }>>(`/admin/mcp/${id}/regenerate-icon`)
}

/**
 * 生成 MCP 图标预览（不落库）——admin 配置面专用（用户侧写端点已移除 2026-10-11）。
 */
export const generateAdminMcpIconPreview = (name: string, description: string) => {
  return post<BaseResponse<{ icon: string }>>('/admin/mcp/generate-icon-preview', {
    body: { name, description },
  })
}

/**
 * 发布后台 MCP Provider 到广场（管理员视角，不校验账号归属）。
 */
export const publishAdminMcp = (id: string) => {
  return post<BaseResponse<null>>(`/admin/mcp/${id}/publish`)
}

/**
 * 取消发布 / 强制下架后台 MCP Provider（管理员视角，不校验账号归属）。
 */
export const unpublishAdminMcp = (id: string) => {
  return post<BaseResponse<null>>(`/admin/mcp/${id}/unpublish`)
}

/**
 * 手动同步 MCP 工具，并返回**真实**同步结果（sync_status / sync_error / synced）。
 *
 * 不得把「接口 200」等同于「已同步到远端」——远端不可达/鉴权失败时接口同样返回 200，
 * 必须依据 data.sync_status 如实提示（体检 P0-5）。
 */
export const syncAdminMcp = (id: string) => {
  return post<BaseResponse<{ sync_status: string; sync_error: string; synced: number }>>(
    `/admin/mcp/${id}/sync`,
  )
}

/**
 * 测试 MCP 连通性（不写库）：返回是否可达、工具数量与失败原因。
 */
export const probeAdminMcp = (id: string) => {
  return post<
    BaseResponse<{ ok: boolean; error: string; reason_code: string; tool_count: number }>
  >(`/admin/mcp/${id}/probe`)
}

/**
 * 删除后台 MCP Provider（进入回收站，可指定留存天数）。
 */
export const deleteAdminMcp = async (
  id: string,
  retentionDays?: number,
): Promise<Record<string, never>> => {
  const response = await del<BaseResponse<Record<string, never>>>(`/admin/mcp/${id}`, {
    body: retentionDays ? { retention_days: retentionDays } : undefined,
  })
  return response.data
}

/**
 * 批量导入结果条目。
 */
export type McpImportResultItem = {
  name: string
  provider_key?: string
  reason?: string
}

/**
 * 批量导入结果汇总。
 */
export type McpImportBatchResult = {
  imported: McpImportResultItem[]
  skipped: McpImportResultItem[]
  failed: McpImportResultItem[]
}

/**
 * URL 预览返回的单个工具信息。
 */
export type McpUrlPreviewTool = {
  name: string
  label?: string
  description?: string
  inputs?: Array<{
    name: string
    type?: string
    description?: string
    required?: boolean
  }>
}

/**
 * URL 预览结果。
 */
export type McpUrlPreviewResult = {
  tools: McpUrlPreviewTool[]
}

/**
 * 通过标准 mcp.json 批量导入 MCP 服务器，并解包接口返回的 data 字段。
 */
export const importAdminMcpJson = async (
  config_json: string,
  overwrite = false,
): Promise<McpImportBatchResult> => {
  const response = await post<BaseResponse<McpImportBatchResult>>(
    '/admin/mcp/import-mcp-json',
    { body: { config_json, overwrite } },
  )
  return response.data
}

/**
 * 预览指定 URL 下的 MCP 工具列表，并解包接口返回的 data 字段。
 */
export const previewAdminMcpUrl = async (
  url: string,
  transport = 'http',
  headers: Array<{ key: string; value: string }> = [],
): Promise<McpUrlPreviewResult> => {
  const response = await post<BaseResponse<McpUrlPreviewResult>>(
    '/admin/mcp/preview-url',
    { body: { url, transport, headers } },
  )
  return response.data
}

/**
 * 通过 URL 一键导入 MCP 服务器，并解包接口返回的 data 字段。
 */
export const importAdminMcpUrl = async (body: {
  url: string
  name: string
  description?: string
  transport?: string
  headers?: Array<{ key: string; value: string }>
  category?: string
  icon?: string
}): Promise<GetMcpProviderResponse['data']> => {
  const response = await post<GetMcpProviderResponse>('/admin/mcp/import-url', { body })
  return response.data
}

/**
 * 通过单 server JSON 配置导入 MCP 服务器，并解包接口返回的 data 字段。
 */
export const importAdminMcpJsonConfig = async (
  config_json: string,
  overwrite = false,
): Promise<McpImportBatchResult> => {
  const response = await post<BaseResponse<McpImportBatchResult>>(
    '/admin/mcp/import-json',
    { body: { config_json, overwrite } },
  )
  return response.data
}
