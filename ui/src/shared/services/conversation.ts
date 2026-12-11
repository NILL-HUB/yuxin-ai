import { get, patch, post } from '@/shared/utils/request'
import type {
  BatchDeleteConversationsResponse,
  ConversationCreditsSummary,
  ConversationExecutionTarget,
  GetConversationMessagesWithPageRequest,
  GetConversationMessagesWithPageResponse,
  GetRecentConversationsResponse,
  GetScheduleGroupRunsResponse,
  GetScheduleGroupsResponse,
} from '@/shared/models/conversation'
import type { BaseResponse } from '@/shared/models/base'

// 获取指定会话的消息列表
export const getConversationMessages = (
  conversation_id: string,
  req: GetConversationMessagesWithPageRequest,
) => {
  return get<GetConversationMessagesWithPageResponse>(
    `/conversations/${conversation_id}/messages`,
    { params: req },
  )
}

  // 会话算力消耗汇总：每条消息的实扣额 + 会话累计（刷新/切换会话后回显）
export const getConversationCredits = (conversation_id: string) => {
  return get<BaseResponse<ConversationCreditsSummary>>(
    `/conversations/${conversation_id}/credits`,
  )
}

// 删除特定的会话（进入回收站，可指定留存天数）
  export const deleteConversation = (conversation_id: string, retentionDays?: number) => {
    return post<BaseResponse<Record<string, unknown>>>(`/conversations/${conversation_id}/delete`, {
      body: retentionDays ? { retention_days: retentionDays } : undefined,
    })
  }

// 批量删除会话（服务端逐个软删除 + 入回收站；无权/已删除的 id 在 failed_ids 返回）
export const batchDeleteConversations = (conversation_ids: string[], retentionDays?: number) => {
  return post<BatchDeleteConversationsResponse>('/conversations/batch-delete', {
    body: {
      conversation_ids,
      ...(retentionDays ? { retention_days: retentionDays } : {}),
    },
  })
}

// 删除特定会话下的指定消息
export const deleteMessage = (conversation_id: string, message_id: string) => {
  return post<BaseResponse<Record<string, unknown>>>(`/conversations/${conversation_id}/messages/${message_id}/delete`)
}

// 对某条回答评价（1-5 星 + 可选文字；同一用户改评覆盖）
export const submitMessageFeedback = (
  conversation_id: string,
  message_id: string,
  payload: {
    rating?: 'positive' | 'negative'
    score?: number
    reason?: string
    comment?: string
  },
) => {
  return post<BaseResponse<Record<string, unknown>>>(
    `/conversations/${conversation_id}/messages/${message_id}/feedback`,
    { body: payload },
  )
}

// 获取指定会话的名称
export const getConversationName = (conversation_id: string) => {
  return get<BaseResponse<{ name: string }>>(`/conversations/${conversation_id}/name`)
}

/** 会话执行位置（云端 / 指定设备）。 */
export const getConversationExecutionTarget = (conversation_id: string) => {
  return get<BaseResponse<ConversationExecutionTarget>>(
    `/conversations/${conversation_id}/execution-target`,
  )
}

/** 切换会话执行位置；只写绑定，在线状态由执行时判定。 */
export const updateConversationExecutionTarget = (
  conversation_id: string,
  target: ConversationExecutionTarget,
) => {
  return patch<BaseResponse<ConversationExecutionTarget>>(
    `/conversations/${conversation_id}/execution-target`,
    { body: target },
  )
}

// 修改指定会话的名称
export const updateConversationName = (conversation_id: string, name: string) => {
  return post<BaseResponse<Record<string, unknown>>>(`/conversations/${conversation_id}/name`, { body: { name } })
}

// 置顶或取消置顶某个会话
export const updateConversationIsPinned = (conversation_id: string, is_pinned: boolean) => {
  return post<BaseResponse<Record<string, unknown>>>(`/conversations/${conversation_id}/is-pinned`, {
    body: { is_pinned },
  })
}

// 获取最近会话列表（主页助手+应用调试）
//
// `deviceId`（可选）：移动端「按执行位置分区」——传 `'cloud'` 仅云端会话、
// 传设备 id 仅该设备会话；不传保持既有混排（桌面端行为不变）。
export const getRecentConversations = (pageSize: number = 20, deviceId?: string) => {
  return get<GetRecentConversationsResponse>(`/conversations/recent`, {
    params: deviceId ? { page_size: pageSize, device_id: deviceId } : { page_size: pageSize },
  })
}

/** 会话位置聚合条目（移动端会话入口用；只有产生过会话的位置才出现） */
export interface ConversationPlacement {
  type: 'cloud' | 'device'
  device_id: string | null
  /** 设备名；设备已移除时为空串（前端以「未知设备」兜底） */
  name: string | null
  /**
   * 该位置当前是否可执行。**服务端唯一权威**（按物理机器身份归并）：
   * 换安装形态/重装后旧 device_id 会被解绑，但同一台机器以新身份在线时仍为 true。
   * 前端禁止再用「该 device_id 是否在设备列表里 online」自行判定。
   */
  online: boolean
  /** 物理机器身份（同机多安装形态相同）；空串 = 旧数据无此信息 */
  machine_key?: string
  count: number
  last_active_at: number | null
}

/**
 * 按执行位置聚合「有会话的」位置（云端置顶、设备按最近活跃降序）。
 *
 * 与 `getRecentConversations(pageSize, deviceId)` 的计数口径一致：
 * 入口显示的会话数 = 点进去看到的列表条数。
 */
export const getConversationPlacements = () => {
  return get<BaseResponse<ConversationPlacement[]>>(`/conversations/placements`)
}

/**
 * 定时任务会话**按任务聚合**（任务卡 + 按天分组的日期列表）。
 *
 * 与 `getRecentConversations` 的分工：后者是"最近会话混排"（助手/调试/公开应用
 * 逐条），定时任务会话不再逐条出现在其中，改由本接口以任务为单位聚合展示。
 */
export const getScheduleGroups = (limit: number = 50) => {
  return get<GetScheduleGroupsResponse>(`/conversations/schedule-groups`, {
    params: { limit },
  })
}

/** 某定时任务的执行明细（可按业务时区日期过滤）；含进入该次执行会话的 id。 */
export const getScheduleGroupRuns = (taskId: string, date: string = '', limit: number = 100) => {
  return get<GetScheduleGroupRunsResponse>(
    `/conversations/schedule-groups/${taskId}/runs`,
    { params: { date, limit } },
  )
}
