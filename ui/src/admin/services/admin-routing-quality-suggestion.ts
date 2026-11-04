import { type BaseResponse } from '@/shared/models/base'
import { get, post } from '@/shared/utils/request'

export type Suggestion = {
  id: string
  target_type: string
  target_id: string
  suggestion_type: string
  severity: string
  reason: string
  evidence: Record<string, unknown>
  status: string
  dismiss_reason?: string
  applied_by?: string
  applied_at?: string
  policy_change_draft_id?: string
}

export type PolicyChangePreview = {
  suggestion_id: string
  policy_type: string
  target_id: string
  before_config: Record<string, unknown>
  after_config: Record<string, unknown>
  diff: Record<string, unknown>
  impact: Record<string, unknown>
  status: string
}

export type PolicyChangeDraft = {
  id: string
  suggestion_id: string
  policy_type: string
  target_id: string
  before_config: Record<string, unknown>
  after_config: Record<string, unknown>
  diff: Record<string, unknown>
  impact: Record<string, unknown>
  status: string
  applied_by?: string
  applied_at?: string
  rolled_back_at?: string
  rollback_reason?: string
}

export const getSuggestions = (status?: string) => {
  return get<BaseResponse<Array<Suggestion>>>(`/admin/routing-quality/suggestions`, {
    params: status ? { status } : undefined,
  })
}

export const acceptSuggestion = (id: string) => {
  return post<BaseResponse<Suggestion>>(`/admin/routing-quality/suggestions/${id}/accept`)
}

export const dismissSuggestion = (id: string, reason: string) => {
  return post<BaseResponse<Suggestion>>(`/admin/routing-quality/suggestions/${id}/dismiss`, {
    body: { reason },
  })
}

export const previewPolicyChange = (id: string) => {
  return get<BaseResponse<PolicyChangePreview>>(
    `/admin/routing-quality/suggestions/${id}/preview`,
  )
}

export const applyPolicyChange = (id: string, previewData: PolicyChangePreview) => {
  return post<BaseResponse<PolicyChangeDraft>>(`/admin/routing-quality/suggestions/${id}/apply`, {
    body: previewData,
  })
}

export const listPolicyChanges = async (status?: string) => {
  // 后端返回 `{items: [...]}`（与其它列表接口一致），表格要求数组；
  // 历史上直接把对象塞进 a-table:data，Arco 在迭代时抛 `n is not iterable`，
  // 整个「调优建议管理」页渲染中断。归一放在 service 层，调用方拿到的永远是数组。
  const resp = await get<BaseResponse<{ items: PolicyChangeDraft[] }>>(
    `/admin/routing-quality/policy-changes`,
    { params: status ? { status } : undefined },
  )
  return {
    ...resp,
    data: resp.data?.items || [],
  } as BaseResponse<Array<PolicyChangeDraft>>
}

export const rollbackPolicyChange = (draftId: string, reason: string) => {
  return post<BaseResponse<PolicyChangeDraft>>(
    `/admin/routing-quality/policy-changes/${draftId}/rollback`,
    {
      body: { reason },
    },
  )
}
