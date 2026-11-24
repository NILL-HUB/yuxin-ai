import type { BaseResponse } from '@/shared/models/base'
import { get } from '@/shared/utils/request'

/** OpenAPI 参数（只声明页面消费的字段） */
export interface OpenAPIParameter {
  name: string
  in: string
  required?: boolean
  'x-required'?: string
  schema?: Record<string, unknown>
}

/** 单个 METHOD + path 的契约 */
export interface OpenAPIOperation {
  tags?: string[]
  operationId?: string
  summary?: string
  description?: string
  parameters?: OpenAPIParameter[]
  requestBody?: Record<string, unknown>
  responses?: Record<string, unknown>
  security?: unknown[]
  'x-auth'?: string
  'x-permission'?: string
  'x-permission-source'?: string
  'x-sse'?: boolean
  'x-params-incomplete'?: boolean
  'x-response-incomplete'?: boolean
  'x-source'?: string
  'x-handler'?: string
}

export interface OpenAPIDocument {
  openapi: string
  info?: { title?: string; version?: string; description?: string }
  paths?: Record<string, Record<string, OpenAPIOperation>>
  components?: { schemas?: Record<string, unknown> }
}

/** 管理端全量契约（openapi:read） */
export const getAdminOpenAPIContract = async (): Promise<OpenAPIDocument> => {
  const response = await get<BaseResponse<OpenAPIDocument>>('/admin/openapi/contract')
  return response.data
}
