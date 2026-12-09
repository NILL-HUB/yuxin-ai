import { get, patch, post } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'

/** 出片草稿的编辑计划（与后端 normalize_plan 同 schema，宽松类型便于透传展示） */
export interface VideoDraftPlan {
  clips?: Array<Record<string, unknown>>
  transitions?: Record<string, unknown>
  audio?: Record<string, unknown>
  subtitles?: Record<string, unknown>
  overlays?: Array<Record<string, unknown>>
  output?: Record<string, unknown>
}

export interface VideoDraftRevision {
  version: number
  change_summary: string
  edited_by: string
  created_at: number
}

export interface VideoDraftPayload {
  draft_id: string
  title: string
  version: number
  /** draft / rendering / rendered / failed */
  status: string
  plan: VideoDraftPlan
  summary: string
  rendered_document_id: string
  rendered_local_path: string
  last_error: string
  source_conversation_id?: string
  created_at: number
  updated_at: number
  revisions?: VideoDraftRevision[]
}

/** 一条路径编辑（与后端编辑原语同契约） */
export interface VideoDraftEdit {
  /** `materialize`（脚本→clips 整表物化）不需要 path，后端允许缺省 */
  path?: string
  op?: 'set' | 'append' | 'remove' | 'move' | 'materialize'
  value?: unknown
  from?: number
  to?: number
}

export interface ApplyEditsResult {
  draft: VideoDraftPayload
  change_summary: string
}

export interface RenderDraftResult {
  /** 异步提交语义：true=已派发渲染（后台进行，轮询 draft.status 看进度） */
  queued: boolean
  draft: VideoDraftPayload
}

export const getVideoDraft = async (draftId: string): Promise<VideoDraftPayload> => {
  const response = await get<BaseResponse<VideoDraftPayload>>(`/video-drafts/${draftId}`)
  return response.data
}

export const listVideoDrafts = async (params?: {
  status?: string
  limit?: number
  /** 只列该会话创建的草稿（工作台按会话隔离；不传则返回账号下全部） */
  conversation_id?: string
}): Promise<VideoDraftPayload[]> => {
  const query = new URLSearchParams()
  if (params?.status) query.set('status', params.status)
  if (params?.limit) query.set('limit', String(params.limit))
  if (params?.conversation_id) query.set('conversation_id', params.conversation_id)
  const suffix = query.toString() ? `?${query.toString()}` : ''
  const response = await get<BaseResponse<{ drafts: VideoDraftPayload[] }>>(
    `/video-drafts${suffix}`,
  )
  return response.data.drafts
}

export const patchVideoDraft = async (
  draftId: string,
  edits: VideoDraftEdit[],
  changeSummary = '',
): Promise<ApplyEditsResult> => {
  const response = await patch<BaseResponse<ApplyEditsResult>>(`/video-drafts/${draftId}`, {
    body: { edits, change_summary: changeSummary },
  })
  return response.data
}

export const renderVideoDraft = async (draftId: string): Promise<RenderDraftResult> => {
  const response = await post<BaseResponse<RenderDraftResult>>(
    `/video-drafts/${draftId}/render`,
    { body: {} },
  )
  return response.data
}

export const rollbackVideoDraft = async (
  draftId: string,
  version: number,
): Promise<VideoDraftPayload> => {
  const response = await post<BaseResponse<VideoDraftPayload>>(
    `/video-drafts/${draftId}/rollback`,
    { body: { version } },
  )
  return response.data
}
