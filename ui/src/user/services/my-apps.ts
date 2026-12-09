import { get, post, ssePost } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import { type MyAppChatRequest, type MyAppListResponse } from '@/shared/models/app-assignment'

export const listMyApps = () => {
  return get<MyAppListResponse>('/my/apps')
}

export const chatWithMyApp = (
  appId: string,
  req: MyAppChatRequest,
  onData: (event_response: Record<string, unknown>) => void,
) => {
  // 四类附件全量下发：后端 dispatch 已支持（2026-12-05 审计补），
  // 前端此前只发 image_urls，音频/视频/文档上传后静默丢失。
  const audioUrls = req.audio_urls || []
  const videoUrls = req.video_urls || []
  const fileUrls = req.file_urls || []
  return ssePost(`/my/apps/${appId}/chat`, {
    body: {
      query: req.query,
      image_urls: req.image_urls || [],
      conversation_id: req.conversation_id || '',
      ...(audioUrls.length > 0 ? { audio_urls: audioUrls } : {}),
      ...(videoUrls.length > 0 ? { video_urls: videoUrls } : {}),
      ...(fileUrls.length > 0 ? { file_urls: fileUrls } : {}),
    },
  }, onData)
}

/** 停止「我的应用」会话：与 chat 同一道使用权校验（fork 应用的使用者也能停） */
export const stopMyAppChat = (appId: string, taskId: string) => {
  return post<BaseResponse<Record<string, unknown>>>(`/my/apps/${appId}/chat/${taskId}/stop`)
}

