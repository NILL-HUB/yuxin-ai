import { get, post, put, del } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'

/** 能力说明书单条：{ 工具ID: { description, parameters } } */
export interface CliToolSpec {
  description?: string
  parameters?: Record<string, unknown>
}

export interface CliProvider {
  id: string
  name: string
  label: string
  description: string
  category: string
  command: string
  args: string[]
  tool_schema: Record<string, CliToolSpec>
  task_keywords: string[]
  timeout_seconds: number
  enabled: boolean
  is_public: boolean
  tool_count: number
}

/** POST/PUT 请求体；PUT 仅处理传入字段（env 未传即保持原值）。
 *  用 type 别名而非 interface：request 的 body 收 Record<string, unknown>，
 *  interface 无隐式索引签名无法赋值（同 admin-skills.ts 的 payload 约定）。 */
export type CliProviderPayload = {
  name?: string
  label?: string
  description?: string
  category?: string
  command?: string
  args?: string[]
  env?: Record<string, string>
  tool_schema?: Record<string, CliToolSpec>
  task_keywords?: string[]
  timeout_seconds?: number
  enabled?: boolean
}

/** 试运行请求：与创建字段一致，但不落库；tool_name 缺省取说明书里第一个工具。 */
export type CliTestRunPayload = {
  command: string
  args?: string[]
  tool_schema: Record<string, CliToolSpec>
  tool_name?: string
  arguments?: Record<string, unknown>
  env?: Record<string, string>
  timeout_seconds?: number
}

export interface CliTestRunResult {
  tool: string
  command: string
  rendered_args: string[]
  is_error: boolean
  output: string
  duration_ms: number
  timeout_seconds: number
}

export const testRunCli = async (payload: CliTestRunPayload): Promise<CliTestRunResult> => {
  const response = await post<BaseResponse<CliTestRunResult>>('/admin/cli/test-run', {
    body: payload,
  })
  return response.data
}

export const listCliProviders = async (): Promise<CliProvider[]> => {
  const response = await get<BaseResponse<{ items: CliProvider[] }>>('/admin/cli')
  return response.data.items
}

export const createCliProvider = async (payload: CliProviderPayload): Promise<string> => {
  const response = await post<BaseResponse<{ id: string }>>('/admin/cli', { body: payload })
  return response.data.id
}

export const updateCliProvider = async (id: string, payload: CliProviderPayload): Promise<void> => {
  await put<BaseResponse<unknown>>(`/admin/cli/${id}`, { body: payload })
}

export const deleteCliProvider = async (id: string): Promise<void> => {
  await del<BaseResponse<unknown>>(`/admin/cli/${id}`)
}
