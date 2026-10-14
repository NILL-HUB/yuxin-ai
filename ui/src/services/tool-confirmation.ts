import { type BaseResponse } from '@/models/base'
import { type ToolConfirmation } from '@/models/tool-confirmation'
import { get, post } from '@/utils/request'

/** 列表接口的原始载荷：后端返回 {items, total}（分页形态），而非裸数组。 */
type ToolConfirmationListPayload = { items?: ToolConfirmation[]; total?: number }

/**
 * 拉取审批列表（status 为空表示全部）。
 *
 * 归一为数组返回：后端列表载荷是 `{items, total}`，此前按「裸数组」声明
 * 导致调用方把 `{items,total}` 当数组用（列表永远渲染为空）。
 */
export const getToolConfirmations = async (status?: string): Promise<ToolConfirmation[]> => {
  const params = status ? { status } : undefined
  const resp = await get<BaseResponse<ToolConfirmationListPayload>>(`/tool-confirmations`, {
    params,
  })
  return resp.data?.items || []
}

export const getToolConfirmation = (id: string) => {
  return get<BaseResponse<ToolConfirmation>>(`/tool-confirmations/${id}`)
}

export const postToolConfirmationConfirm = (id: string) => {
  return post<BaseResponse<ToolConfirmation>>(`/tool-confirmations/${id}/confirm`)
}

export const postToolConfirmationCancel = (id: string) => {
  return post<BaseResponse<ToolConfirmation>>(`/tool-confirmations/${id}/cancel`)
}

export const postToolConfirmationRedirect = (id: string, message: string) => {
  return post<BaseResponse<{ redirected: boolean }>>(`/tool-confirmations/${id}/redirect`, {
    body: { message },
  })
}

export const pollPendingConfirmations = (
  interval: number,
  callback: (confirmations: ToolConfirmation[]) => void,
) => {
  const fetchPending = () => {
    void getToolConfirmations('pending')
      .then((items) => callback(items))
      .catch(() => {})
  }
  void fetchPending()
  const timerId = window.setInterval(fetchPending, interval)
  return () => {
    window.clearInterval(timerId)
  }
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
