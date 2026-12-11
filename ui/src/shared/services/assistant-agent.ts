import { get, post, ssePost } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import { getAppLocale } from '@/shared/i18n'
import type {
  GetAssistantAgentCapabilitiesResponse,
  GetAssistantAgentConversationsResponse,
  GetAssistantAgentMessagesWithPageRequest,
  GetAssistantAgentMessagesWithPageResponse,
} from '@/shared/models/assistant-agent'

// 与辅助Agent进行对话
// device_id：会话级设备绑定（可选）——传字符串则随请求下传（空串=解绑），
// 不传（undefined）表示不改动现有绑定；仅显式传入时才出现在请求体里。
//
// 附件（2026-12-04 修断链）：此前只发 image_urls，音频/视频 URL 明明已经上传、
// 也塞进了本地消息对象，却**从未进入 HTTP 请求体**——后端 schema 与消费逻辑
// 都齐备，白白断在服务层。现在四类附件全部下发；文档用 key（`/upload-files/file`
// 返回的是对象存储 key，不是 URL）。
export type AssistantChatAttachments = {
  audio_urls?: string[]
  video_urls?: string[]
  /** 文档附件的 upload_file key 列表 */
  file_urls?: string[]
}

export const assistantAgentChat = (
  query: string,
  image_urls: string[] = [],
  conversation_id: string = '',
  onData: (event_response: Record<string, unknown>) => void,
  device_id?: string,
  signal?: AbortSignal,
  new_conversation: boolean = false,
  attachments: AssistantChatAttachments = {},
) => {
  const audioUrls = attachments.audio_urls || []
  const videoUrls = attachments.video_urls || []
  const fileUrls = attachments.file_urls || []
  return ssePost(
    `/assistant-agent/chat`,
    {
      body: {
        query,
        image_urls,
        conversation_id,
        ...(audioUrls.length > 0 ? { audio_urls: audioUrls } : {}),
        ...(videoUrls.length > 0 ? { video_urls: videoUrls } : {}),
        ...(fileUrls.length > 0 ? { file_urls: fileUrls } : {}),
        ...(new_conversation ? { new_conversation: true } : {}),
        ...(typeof device_id === 'string' ? { device_id } : {}),
      },
      // 用户点「停止」时中止 SSE：后端生成器收到 GeneratorExit 后立即取消本轮
      // CancelToken，浏览器等阻塞工具随之终止；只调 stop 接口的话，正在执行的
      // 工具要等自身超时才退出（用户实测：中断后浏览器自动化仍在跑）。
      signal,
      headers: {
        'Accept-Language': getAppLocale(),
        'X-App-Locale': getAppLocale(),
      },
    },
    onData,
  )
}

/** 从断点续跑一个失败 run（后端仅在存在 pending checkpoint 时可用）。 */
export const resumeAssistantAgentChat = (
  run_id: string,
  onData: (event_response: Record<string, unknown>) => void,
  signal?: AbortSignal,
) => {
  return ssePost(
    `/assistant-agent/chat/runs/${encodeURIComponent(run_id)}/resume`,
    {
      body: {},
      signal,
      headers: {
        'Accept-Language': getAppLocale(),
        'X-App-Locale': getAppLocale(),
      },
    },
    onData,
  )
}

// 生成辅助Agent首页个性化介绍
export const assistantAgentGenerateIntroduction = (
  onData: (event_response: Record<string, unknown>) => void,
  signal?: AbortSignal,
) => {
  return ssePost(
    `/assistant-agent/introduction`,
    {
      body: {},
      signal,
      headers: {
        'Accept-Language': getAppLocale(),
        'X-App-Locale': getAppLocale(),
      },
    },
    onData,
  )
}

// 获取辅助 Agent 当前能力
export const getAssistantAgentCapabilities = () => {
  return get<GetAssistantAgentCapabilitiesResponse>(`/assistant-agent/capabilities`)
}

/** 后台任务状态（终端卡轮询用）：与 agent_progress 同构的展示载荷。 */
export type BackgroundTaskProgressPayload = {
  stage?: string
  status?: string
  tool_kind?: string
  background?: boolean
  task_id?: string
  command?: string
  cwd?: string
  shell?: string
  exit_code?: number
  output_preview?: string
  output_lines?: number
  output_truncated?: boolean
  summary?: string
  duration_ms?: number
}

export type BackgroundTaskStatusResponse = {
  ok: boolean
  status?: string
  progress?: BackgroundTaskProgressPayload
  error?: string
}

// 任务会话：主会话下的子任务（inline 只读回看 / detached 子会话）
export const getConversationTasks = (conversation_id: string) => {
  return get<BaseResponse<Array<Record<string, unknown>>>>(
    `/conversations/${conversation_id}/tasks`,
  )
}

export const getConversationTaskDetail = (
  conversation_id: string,
  task_session_id: string,
) => {
  return get<BaseResponse<Record<string, unknown>>>(
    `/conversations/${conversation_id}/tasks/${task_session_id}`,
  )
}

export const detachConversationTask = (
  conversation_id: string,
  task_session_id: string,
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/conversations/${conversation_id}/tasks/${task_session_id}/detach`,
    {},
  )
}

// 查询本机后台任务状态（后台卡片在 SSE 结束后继续轮询，完成后覆盖为终态）
export const getBackgroundTaskStatus = (task_id: string) => {
  return get<BaseResponse<BackgroundTaskStatusResponse>>(
    `/assistant-agent/background-tasks/${encodeURIComponent(task_id)}`,
  )
}

// 停止与辅助Agent进行对话
export const stopAssistantAgentChat = (task_id: string) => {
  return post<BaseResponse<Record<string, unknown>>>(`/assistant-agent/chat/${task_id}/stop`)
}

// ---- 任务化对话 run（断线后任务继续，客户端可查状态/重订阅/取消）----

export type ChatRunStatus = {
  run_id: string
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'
  conversation_id: string
  message_id: string
  error: string
  answer_preview: string
  /** 失败分类（transient/timeout/...）：用于提示与排查 */
  failure_kind?: string
  /** 失败是否可重试（后端分类结果） */
  retryable?: boolean
  /** 真断点续跑令牌（仅存在 pending checkpoint 时下发） */
  resume_token?: { thread_id?: string; agent?: string }
  created_at: string
  updated_at: string
  started_at: string
  finished_at: string
  cancel_requested: boolean
}

export const getChatRunStatus = (run_id: string) => {
  return get<BaseResponse<ChatRunStatus>>(
    `/assistant-agent/chat/runs/${encodeURIComponent(run_id)}`,
  )
}

/** 会话当前进行中的 run（进入会话时恢复工作步骤的数据源）。 */
export interface ConversationActiveRun {
  run_id: string
  message_id: string
  status: string
  conversation_id: string
  entry_kind: string
  query: string
  frame_count: number
  answer_preview: string
}

export const getConversationActiveRun = (conversation_id: string) => {
  return get<BaseResponse<{ run: ConversationActiveRun | null }>>(
    `/assistant-agent/conversations/${encodeURIComponent(conversation_id)}/active-run`,
  )
}

/** 停止 run。pauseQueue=false 用于「立即发送（打断）」：队列继续在下一轮消费。 */
export const stopChatRun = (
  run_id: string,
  options: { pauseQueue?: boolean } = {},
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/assistant-agent/chat/runs/${encodeURIComponent(run_id)}/stop`,
    { body: { pause_queue: options.pauseQueue !== false } },
  )
}

/** 停止超时兜底：强制把 run 状态机收口到 cancelled。 */
export const forceStopChatRun = (
  run_id: string,
  options: { pauseQueue?: boolean } = {},
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/assistant-agent/chat/runs/${encodeURIComponent(run_id)}/force-stop`,
    { body: { pause_queue: options.pauseQueue !== false } },
  )
}

// 获取当前登录账号的辅助 Agent 对话历史列表
export const getAssistantAgentMessagesWithPage = (
  req?: GetAssistantAgentMessagesWithPageRequest,
) => {
  return get<GetAssistantAgentMessagesWithPageResponse>(`/assistant-agent/messages`, {
    params: req,
  })
}

// 获取当前登录账号的辅助 Agent 最近会话列表
export const getAssistantAgentConversations = (limit: number = 20) => {
  return get<GetAssistantAgentConversationsResponse>(`/assistant-agent/conversations`, {
    params: { limit },
  })
}

// 清空当前登录账号与辅助 Agent 的对话列表
export const deleteAssistantAgentConversation = () => {
  return post<BaseResponse<Record<string, unknown>>>(`/assistant-agent/delete-conversation`)
}

/** 主页会话路由（移动端首屏）：判断新消息是续接旧会话还是新话题。 */
export interface HomeRouteCandidate {
  conversation_id: string
  title: string
  summary: string
  score?: number
}

export interface HomeRouteResponse {
  decision: 'new' | 'resume' | 'clarify'
  conversation_id?: string | null
  confidence?: number
  reason?: string
  candidates: HomeRouteCandidate[]
}

export const homeRoute = (query: string) => {
  return post<BaseResponse<HomeRouteResponse>>('/assistant-agent/home-route', {
    body: { query },
  })
}

/** 管理端 run 状态（admin token 不能访问用户端 run 接口）。 */
export const getAdminChatRunStatus = (run_id: string) => {
  return get<BaseResponse<Record<string, unknown>>>(
    `/admin/chat-runs/${encodeURIComponent(run_id)}`,
  )
}

/** 管理端停止 run。 */
export const stopAdminChatRun = (
  run_id: string,
  options: { pauseQueue?: boolean } = {},
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/admin/chat-runs/${encodeURIComponent(run_id)}/stop`,
  )
}
