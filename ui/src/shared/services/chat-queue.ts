// 对话排队（运行中插话的「排队等待」）：服务端 Redis 队列，多端可见可管理。
import type { BaseResponse } from '@/shared/models/base'
import { del, get, post } from '@/shared/utils/request'

export interface ChatQueueItem {
  id: string
  conversation_id: string
  query: string
  image_urls: string[]
  device_id: string | null
  reasoning_effort: string
  /** 执行器类型（后端按会话来源补全，前端只读展示/调试） */
  entry_kind?: string
  entry_payload?: Record<string, unknown>
  created_by: string
  created_at: string
}

export interface ChatQueueSnapshot {
  items: ChatQueueItem[]
  paused: boolean
  running: boolean
  /** 服务端派发/外部 run：当前执行中的 run（用于「执行中」状态与逐字接管） */
  active_run_id?: string
  active_message_id?: string
  active_frame_count?: number
  /**
   * 正在被执行的那条排队消息（出队后由 run 承接）。
   * 跨端一致：任何设备打开的会话都能看到「第 1 条已消费并在执行」，
   * 而不是发现列表凭空少一条。
   */
  active_queue_item_id?: string
  active_queue_query?: string
}

export interface ChatQueueClaimResult {
  item: ChatQueueItem | null
  claim_token: string
}

export interface EnqueueChatQueuePayload {
  query: string
  image_urls?: string[]
  audio_urls?: string[]
  video_urls?: string[]
  device_id?: string | null
  reasoning_effort?: string
}

/** 队列接口面（普通入口与 admin 调试共用同一套语义，只是路由前缀不同）。 */
export interface ChatQueueApi {
  get(conversationId: string): Promise<BaseResponse<ChatQueueSnapshot>>
  enqueue(
    conversationId: string,
    payload: EnqueueChatQueuePayload,
  ): Promise<BaseResponse<{ item: ChatQueueItem }>>
  remove(conversationId: string, itemId: string): Promise<BaseResponse<{ removed: boolean }>>
  setPaused(conversationId: string, paused: boolean): Promise<BaseResponse<{ paused: boolean }>>
  claim(conversationId: string): Promise<BaseResponse<ChatQueueClaimResult>>
  ack(
    conversationId: string,
    itemId: string,
    claimToken: string,
  ): Promise<BaseResponse<{ acknowledged: boolean }>>
  release(
    conversationId: string,
    itemId: string,
    claimToken: string,
  ): Promise<BaseResponse<{ released: boolean }>>
}

export const createChatQueueApi = (base: (conversationId: string) => string): ChatQueueApi => ({
  get: (conversationId) => get<BaseResponse<ChatQueueSnapshot>>(base(conversationId)),
  enqueue: (conversationId, payload) =>
    post<BaseResponse<{ item: ChatQueueItem }>>(base(conversationId), {
      body: { ...payload } as Record<string, unknown>,
    }),
  remove: (conversationId, itemId) =>
    del<BaseResponse<{ removed: boolean }>>(
      `${base(conversationId)}/${encodeURIComponent(itemId)}`,
    ),
  setPaused: (conversationId, paused) =>
    post<BaseResponse<{ paused: boolean }>>(`${base(conversationId)}/pause`, {
      body: { paused },
    }),
  claim: (conversationId) =>
    post<BaseResponse<ChatQueueClaimResult>>(`${base(conversationId)}/claim`),
  ack: (conversationId, itemId, claimToken) =>
    post<BaseResponse<{ acknowledged: boolean }>>(`${base(conversationId)}/ack`, {
      body: { item_id: itemId, claim_token: claimToken },
    }),
  release: (conversationId, itemId, claimToken) =>
    post<BaseResponse<{ released: boolean }>>(`${base(conversationId)}/release`, {
      body: { item_id: itemId, claim_token: claimToken },
    }),
})

/** 用户侧（助手 / 我的应用 / Web App 的 debugger/web_app 会话）。 */
export const chatQueueApi = createChatQueueApi(
  (conversationId) =>
    `/assistant-agent/conversations/${encodeURIComponent(conversationId)}/queue`,
)

/** 管理端应用调试（admin token 不能访问用户端接口，走 /admin 前缀的同一队列服务）。 */
export const adminChatQueueApi = (appId: string) =>
  createChatQueueApi(
    (conversationId) =>
      `/admin/apps/${encodeURIComponent(appId)}/conversations/${encodeURIComponent(conversationId)}/queue`,
  )
