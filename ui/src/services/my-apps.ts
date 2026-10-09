import { get, post, ssePost } from '@/utils/request'
import type { BaseResponse } from '@/models/base'
import { type MyAppChatRequest, type MyAppListResponse } from '@/models/app-assignment'

export const listMyApps = () => {
  return get<MyAppListResponse>('/my/apps')
}

export const chatWithMyApp = (
  appId: string,
  req: MyAppChatRequest,
  onData: (event_response: Record<string, unknown>) => void,
) => {
  return ssePost(`/my/apps/${appId}/chat`, {
    body: {
      query: req.query,
      image_urls: req.image_urls || [],
      conversation_id: req.conversation_id || '',
    },
  }, onData)
}

/** 停止「我的应用」会话：与 chat 同一道使用权校验（fork 应用的使用者也能停） */
export const stopMyAppChat = (appId: string, taskId: string) => {
  return post<BaseResponse<Record<string, unknown>>>(`/my/apps/${appId}/chat/${taskId}/stop`)
}

