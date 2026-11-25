import { type BasePaginatorRequest, type BasePaginatorResponse, type BaseResponse } from '@/shared/models/base'

// 获取指定会话消息列表请求结构
export type GetConversationMessagesWithPageRequest = BasePaginatorRequest & {
  created_at: number
}

// 获取指定会话消息列表响应结构
/** 会话算力消耗汇总：每条消息的实扣额 + 会话累计（服务端权威口径）。 */
export type ConversationCreditsSummary = {
  total_credits: number
  message_credits: Record<string, number>
}

/** 会话执行位置：cloud=云端（desktop_device_id=NULL），device=指定设备。 */
export type ConversationExecutionTarget = {
  scope: 'cloud' | 'device'
  device_id: string
}

export type GetConversationMessagesWithPageResponse = BasePaginatorResponse<{
  id: string
  conversation_id: string
  query: string
  image_urls: string[]
  input_parts: Array<Record<string, unknown>>
  answer: string
  answer_parts: Array<Record<string, unknown>>
  artifacts: Array<Record<string, unknown>>
  total_token_count: number
  latency: number
  agent_thoughts: {
    id: string
    position: number
    event: string
    thought: string
    observation: string
    tool: string
    tool_input: Record<string, unknown>
    latency: number
    created_at: number
  }[]
  suggested_questions: string[]
  /** 消息终态：normal / stop / timeout / error（历史消息用于还原进度卡终态） */
  status?: string
  stopped?: boolean
  created_at: number
}>

export type RecentConversation = {
  id: string
  name: string
  // 后端 `/conversations/recent` 与搜索**不再返回逐条 schedule 会话**（改为按任务
  // 聚合，见 `ScheduleGroup`），故此处不再包含 'schedule'。
  source_type: 'assistant_agent' | 'app_debugger' | 'public_app'
  invoke_from?: string
  app_id: string
  app_name: string
  agent_name: string
  message_id: string
  is_active: boolean
  latest_message_at: number
  created_at: number
  /** 执行位置：NULL=云端；否则为设备 id（移动端会话列表的位置标识） */
  desktop_device_id?: string | null
  human_message: string
  ai_message: string
}

export type GetRecentConversationsResponse = BaseResponse<RecentConversation[]>

/** 批量删除会话结果：无权 / 不存在 / 已删除的 id 会出现在 `failed_ids`。 */
export type BatchDeleteConversationsResponse = BaseResponse<{
  deleted_count: number
  failed_ids: string[]
}>

/**
 * 定时任务会话的**按天**分组（后端 `GET /conversations/schedule-groups`）。
 *
 * `latest_conversation_id` 是该天最近一次执行的会话 id —— 点进去即可看上下文、
 * 继续对话（服务端已放开定时任务会话的读取与续聊）。
 */
export type ScheduleGroupDate = {
  date: string
  count: number
  latest_conversation_id: string
}

/** 一个定时任务的聚合卡：任务信息 + 执行次数 + 按天分组。 */
export type ScheduleGroup = {
  schedule_task_id: string
  task_name: string
  trigger_type: string
  cron_humanized: string
  /** 间隔触发的结构化配置（前端按语言格式化，避免英文界面残留中文） */
  interval_config?: Record<string, number | string> | null
  /** 单次任务的执行时刻（秒级时间戳） */
  run_at?: number | null
  enabled: boolean
  /** 任务已被删除（名称回退会话名），卡片据此提示 */
  task_deleted: boolean
  run_count: number
  last_run_at: number
  dates: ScheduleGroupDate[]
}

export type GetScheduleGroupsResponse = BaseResponse<ScheduleGroup[]>

/** 某次执行明细（`GET /conversations/schedule-groups/<task_id>/runs`）。 */
export type ScheduleGroupRun = {
  conversation_id: string
  name: string
  created_at: number
  human_message: string
  ai_message: string
}

export type GetScheduleGroupRunsResponse = BaseResponse<ScheduleGroupRun[]>
