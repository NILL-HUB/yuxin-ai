import { Message } from '@arco-design/web-vue'

import { i18n } from '@/shared/i18n'
import { type BaseResponse } from '@/shared/models/base'
import { type ToolConfirmation } from '@/shared/models/tool-confirmation'
import { get, post } from '@/shared/utils/request'

/** 列表接口的载荷：后端返回 {items, total}（分页形态），而非裸数组。 */
export type ToolConfirmationListPayload = { items: ToolConfirmation[]; total: number }

export type ToolConfirmationListParams = {
  status?: string
  current_page?: number
  page_size?: number
}

/**
 * 拉取审批列表（分页）。
 *
 * 审批历史会持续累积，接口必须带分页参数；返回 {items, total} 供分页条使用。
 */
export const getToolConfirmations = async (
  params: ToolConfirmationListParams = {},
): Promise<ToolConfirmationListPayload> => {
  const resp = await get<BaseResponse<ToolConfirmationListPayload>>(`/tool-confirmations`, {
    params,
  })
  return {
    items: resp.data?.items || [],
    total: resp.data?.total || 0,
  }
}

export const getToolConfirmation = (id: string) => {
  return get<BaseResponse<ToolConfirmation>>(`/tool-confirmations/${id}`)
}

/** remember=true：同时写入「以后不再询问」授权（后端按安全边界决定是否可授权）。 */
export const postToolConfirmationConfirm = (id: string, remember = false) => {
  return post<BaseResponse<ToolConfirmation>>(`/tool-confirmations/${id}/confirm`, {
    body: { remember },
  })
}

/**
 * 「确认执行」的唯一入口：统一带成功提示。
 *
 * 历史问题：同一动作有 5 份实现、3 种反馈行为 —— /approvals 与移动端有 toast，
 * 对话内确认卡（首页/应用对话/Web App 预览/管理端预览调试）与桌面 widget 成功静默，
 * 用户点完不知道是否生效。失败时 rethrow，调用点据此保留确认卡并恢复可操作状态。
 */
export const confirmToolConfirmation = async (id: string, remember = false) => {
  const resp = await postToolConfirmationConfirm(id, remember)
  Message.success(i18n.global.t('approvals.confirmed') as string)
  return resp
}

export const postToolConfirmationCancel = (id: string) => {
  return post<BaseResponse<ToolConfirmation>>(`/tool-confirmations/${id}/cancel`)
}

export const postToolConfirmationRedirect = (id: string, message: string) => {
  return post<BaseResponse<{ redirected: boolean }>>(`/tool-confirmations/${id}/redirect`, {
    body: { message },
  })
}

/**
 * 短信审批通知开关（审批页；默认开启、可关闭）。
 *
 * 打开后：审批创建时除 WS/系统推送外，还会向已绑定手机号发送短信（带短码，
 * 可直接回复 Y{短码} / N{短码} 决议）。手机 APP 审批页复用同一接口。
 */
export const getSmsNotifyPreference = async (): Promise<{
  enabled: boolean
  available: boolean
}> => {
  const resp = await get<
    BaseResponse<{ sms_notify_enabled?: boolean; sms_notify_available?: boolean }>
  >(`/account`)
  return {
    enabled: Boolean(resp.data?.sms_notify_enabled),
    // 通道未就绪（未配置通知模板）时不显示开关——「未配置即停机」
    available: Boolean(resp.data?.sms_notify_available),
  }
}

export const updateSmsNotifyPreference = (enabled: boolean) => {
  return post<BaseResponse<{ sms_notify_enabled: boolean }>>(`/account/sms-notify`, {
    body: { enabled },
  })
}
