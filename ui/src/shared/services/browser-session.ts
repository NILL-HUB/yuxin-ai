import { type BaseResponse } from '@/shared/models/base'
import { get, post } from '@/shared/utils/request'

/** 浏览器会话画面（右侧工作台轮询用）。session_id = conversation_id。 */
export type BrowserSessionPolicy = {
  read_only?: boolean
  allowed_origins?: string[]
}

export type BrowserSessionTab = {
  id: string
  url?: string
  title?: string
}

export type BrowserSessionSnapshot = {
  ok: boolean
  session_id: string
  url?: string
  title?: string
  image_data_url?: string
  width?: number
  height?: number
  error?: string
  error_code?: string
  channel?: string
  policy?: BrowserSessionPolicy
  tab?: string
  tabs?: BrowserSessionTab[]
}

const sessionPath = (sessionId: string) =>
  `/space/browser-sessions/${encodeURIComponent(sessionId)}`

export const getBrowserSessionSnapshot = async (
  sessionId: string,
  deviceId = '',
  tab = '',
): Promise<BrowserSessionSnapshot> => {
  const params: Record<string, string> = {}
  if (deviceId) params.device_id = deviceId
  if (tab) params.tab = tab
  const resp = await get<BaseResponse<BrowserSessionSnapshot>>(sessionPath(sessionId), {
    params,
  })
  return (
    resp.data || {
      ok: false,
      session_id: sessionId,
      error: '',
      error_code: 'empty_response',
    }
  )
}

export const executeBrowserSessionAction = async (
  sessionId: string,
  payload: {
    action:
      | 'navigate'
      | 'back'
      | 'reload'
      | 'click'
      | 'type'
      | 'press'
      | 'scroll'
      | 'wait'
      | 'click_xy'
      | 'type_text'
      | 'press_key'
      | 'tabs'
      | 'close_tab'
    url?: string
    selector?: string
    text?: string
    wait_ms?: number
    /** click_xy：viewport 像素坐标（由截图显示尺寸换算） */
    x?: number
    y?: number
    /** press_key：按键名 */
    key?: string
    /** 目标标签页 id（缺省 default） */
    tab?: string
  },
  deviceId = '',
): Promise<{ ok: boolean; session_id: string; error?: string; url?: string; title?: string; channel?: string }> => {
  const resp = await post<
    BaseResponse<{ ok: boolean; session_id: string; error?: string; url?: string; title?: string; channel?: string }>
  >(`${sessionPath(sessionId)}/action`, {
    body: {
      ...payload,
      ...(deviceId ? { device_id: deviceId } : {}),
    },
  })
  return resp.data || { ok: false, session_id: sessionId }
}

export const closeBrowserSession = async (
  sessionId: string,
  deviceId = '',
): Promise<{ ok: boolean; session_id: string; error?: string }> => {
  const resp = await post<BaseResponse<{ ok: boolean; session_id: string; error?: string }>>(
    `${sessionPath(sessionId)}/close`,
    { params: deviceId ? { device_id: deviceId } : {} },
  )
  return resp.data || { ok: false, session_id: sessionId }
}

/** 浏览器 handoff：Agent 在等待用户完成验证码/登录。 */
export type BrowserSessionHandoff = {
  ok: boolean
  active: boolean
  session_id: string
  confirmation_id?: string
  reason?: string
  url?: string
}

export const getBrowserSessionHandoff = async (
  sessionId: string,
): Promise<BrowserSessionHandoff> => {
  const resp = await get<BaseResponse<BrowserSessionHandoff>>(
    `${sessionPath(sessionId)}/handoff`,
  )
  return resp.data || { ok: false, active: false, session_id: sessionId }
}

export const continueBrowserSessionHandoff = async (
  sessionId: string,
): Promise<{ ok: boolean; session_id: string; confirmation_id?: string; status?: string; error?: string }> => {
  const resp = await post<
    BaseResponse<{
      ok: boolean
      session_id: string
      confirmation_id?: string
      status?: string
      error?: string
    }>
  >(`${sessionPath(sessionId)}/handoff/continue`)
  return resp.data || { ok: false, session_id: sessionId }
}
