// 行动授权与单槽撤销（B-7）：用户只看到「后果」，看不到任何工具清单。
import { type BaseResponse } from '@/shared/models/base'
import { del, get, post, put } from '@/shared/utils/request'

export type ActionConsequence =
  | 'read'
  | 'write_local'
  | 'external_send'
  | 'spend_money'
  | 'delete'

export interface ActionGrants {
  read: boolean
  write_local: boolean
  external_send: boolean
  spend_money: boolean
  delete: boolean
  /** 资金类恒为 true：开关只表达意愿，执行永远需要确认 */
  spend_money_locked: boolean
}

export interface UndoEntry {
  id: string
  action_type: string
  target_type: string
  target_id: string
  summary: string
  status: string
  created_at: string | null
}

export const getActionGrants = () =>
  get<BaseResponse<ActionGrants>>('/account/action-grants')

export const updateActionGrants = (
  payload: Partial<Record<ActionConsequence, boolean>>,
) =>
  put<BaseResponse<ActionGrants>>('/account/action-grants', { body: payload })

/** 用户级「以后不再询问」授权（tool_name 仅用于撤销，不在界面上展示）。 */
export interface ToolGrant {
  tool_name: string
  consequence: ActionConsequence | 'unknown'
  source: string
  reason: string
  created_at: string | null
}

export const listToolGrants = () =>
  get<BaseResponse<{ list: ToolGrant[] }>>('/account/tool-grants')

export const revokeToolGrant = (toolName: string) =>
  del<BaseResponse<{ revoked: boolean }>>(
    `/account/tool-grants/${encodeURIComponent(toolName)}`,
  )

export const getCurrentUndo = () =>
  get<BaseResponse<UndoEntry | null>>('/account/undo-current')

export const undoLastAction = () =>
  post<BaseResponse<{ ok: boolean; reason: string; entry: UndoEntry }>>(
    '/account/undo',
  )
