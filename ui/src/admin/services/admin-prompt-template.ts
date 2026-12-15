// ui/src/services/admin-prompt-template.ts
import { get, patch, post } from '@/shared/utils/request'

export interface PromptTemplateItem {
  prompt_key: string
  name: string
  category: string
  description: string
  /** 列表接口返回空串（不再传输全量正文）；编辑时按需拉取详情 */
  content: string
  /** 列表元数据里的 200 字预览 */
  content_preview?: string
  variables: Record<string, unknown>
  source: string
  version: number
  enabled?: boolean
  /** 是否可删除（仅系统提示词库 YAML 来源为 true；prompt_template 表来源不可删除） */
  deletable?: boolean
  updated_at: number
}

export interface PromptTemplateDetail extends PromptTemplateItem {
  source_path: string | null
  content_hash: string
  enabled: boolean
  created_at: number
}

export interface PromptTemplateListResponse {
  items: PromptTemplateItem[]
}

type Envelope<T> = { code: string; message: string; data: T }

export async function listPromptTemplates(params?: {
  category?: string
}): Promise<PromptTemplateListResponse> {
  const res = await get<Envelope<PromptTemplateListResponse>>('/admin/prompt-templates', { params })
  return res.data
}

export async function getPromptTemplate(promptKey: string): Promise<PromptTemplateDetail> {
  const res = await get<Envelope<PromptTemplateDetail>>(`/admin/prompt-templates/${promptKey}`)
  return res.data
}

export type UpdatePromptTemplatePayload = {
  content?: string
  description?: string
  enabled?: boolean
}

export async function updatePromptTemplate(
  promptKey: string,
  payload: UpdatePromptTemplatePayload
): Promise<PromptTemplateDetail> {
  const res = await patch<Envelope<PromptTemplateDetail>>(`/admin/prompt-templates/${promptKey}`, { body: payload })
  return res.data
}

export async function resetPromptTemplate(promptKey: string): Promise<PromptTemplateDetail> {
  const res = await post<Envelope<PromptTemplateDetail>>(`/admin/prompt-templates/${promptKey}/reset`)
  return res.data
}
