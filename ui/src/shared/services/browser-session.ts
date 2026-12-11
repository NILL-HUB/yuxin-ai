import { type BaseResponse } from '@/shared/models/base'
import { get, post } from '@/shared/utils/request'

/** 浏览器会话画面（右侧工作台轮询用）。session_id = conversation_id。 */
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
}

const sessionPath = (sessionId: string) =>
  `/space/browser-sessions/${encodeURIComponent(sessionId)}`

export const getBrowserSessionSnapshot = async (
  sessionId: string,
  deviceId = '',
): Promise<BrowserSessionSnapshot> => {
  const resp = await get<BaseResponse<BrowserSessionSnapshot>>(sessionPath(sessionId), {
    params: deviceId ? { device_id: deviceId } : {},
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
    url?: string
    selector?: string
    text?: string
    wait_ms?: number
    /** click_xy：viewport 像素坐标（由截图显示尺寸换算） */
    x?: number
    y?: number
    /** press_key：按键名 */
    key?: string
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
