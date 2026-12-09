import { type BaseResponse } from '@/shared/models/base'

export type MyApp = {
  id: string
  name: string
  icon: string
  description: string
  created_at: number | null
  source: 'forked'
  status?: string
  can_edit?: boolean
}
export type MyAppListResponse = BaseResponse<{ list: MyApp[] }>
export type MyAppChatRequest = {
  query: string
  image_urls?: string[]
  audio_urls?: string[]
  video_urls?: string[]
  /** 文档附件的 upload_file key 列表 */
  file_urls?: string[]
  conversation_id?: string
}
