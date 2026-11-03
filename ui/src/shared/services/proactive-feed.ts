// 小钰动态（主动产出统一收件箱）+ 信任账本。
// N1：只读写 feed，不做推送；反馈会写入记忆层（curated 记忆）。
import { type BaseResponse } from '@/shared/models/base'
import { get, post, put } from '@/shared/utils/request'

export interface ProactiveFeedItem {
  id: string
  kind: string
  title: string
  summary: string
  reason: string
  payload: Record<string, unknown>
  source_type: string
  source_id: string
  priority: 'low' | 'normal' | 'high'
  status: 'unread' | 'read' | 'acted' | 'dismissed'
  feedback: 'useful' | 'not_useful' | 'mute_kind' | null
  created_at: string | null
}

export interface ProactiveFeedListResponse {
  list: ProactiveFeedItem[]
  total: number
  page: number
  page_size: number
}

export const listProactiveFeed = (params: {
  page?: number
  page_size?: number
  status?: string
  /** action = 需要用户决定的条目（审批页「小钰需要你决定」区块） */
  scope?: 'pending' | 'processed' | 'action' | 'all'
  kind?: string
}) => {
  return get<BaseResponse<ProactiveFeedListResponse>>('/proactive-feed', { params })
}

export const markProactiveFeedRead = (id: string) => {
  return post<BaseResponse<ProactiveFeedItem>>(`/proactive-feed/${id}/read`)
}

/** 真正处理掉（知道了/不再提醒）：落 dismissed，列表与待办都不再出现。 */
export const dismissProactiveFeed = (id: string) => {
  return post<BaseResponse<ProactiveFeedItem>>(`/proactive-feed/${id}/dismiss`)
}

export const getProactiveFeedUnreadCount = () => {
  return get<BaseResponse<{ count: number }>>('/proactive-feed/unread-count')
}

/** 待人处理数量（只算 confirm/execute/requires_action）。 */
export const getProactiveFeedAttentionCount = () => {
  return get<BaseResponse<{ count: number }>>('/proactive-feed/attention-count')
}

export const feedbackProactiveFeed = (
  id: string,
  action: 'useful' | 'not_useful' | 'mute_kind',
) => {
  return post<BaseResponse<ProactiveFeedItem>>(`/proactive-feed/${id}/feedback`, {
    body: { action },
  })
}

export type ProactivityLevel = 'results_only' | 'opportunities' | 'autonomous'

export const getProactiveSettings = () => {
  return get<
    BaseResponse<{
      level: ProactivityLevel
      levels: ProactivityLevel[]
      quiet_hours: { start: number; end: number }
      auto_adjust: boolean
      timezone: string
      active_profile: {
        days: number
        samples: number
        weighted_samples?: number
        weighting?: string
        half_life_days?: number
        active_hours: number[]
        quiet_hours: { start: number; end: number } | null
      }
    }>
  >('/proactive-feed/settings')
}

export const updateProactiveSettings = (payload: {
  level?: ProactivityLevel
  quiet_hours?: { start: number; end: number }
  auto_adjust?: boolean
  timezone?: string
}) => {
  return put<BaseResponse<{ level: ProactivityLevel; quiet_hours: { start: number; end: number }; auto_adjust: boolean }>>(
    '/proactive-feed/settings',
    { body: payload },
  )
}


export interface ProactiveTrustStats {
  days: number
  useful: number
  not_useful: number
  mute_kind: number
  by_kind: Array<{ kind: string; feedback: string; count: number }>
}

export const getProactiveTrustStats = (days = 30) => {
  return get<BaseResponse<ProactiveTrustStats>>('/proactive-feed/trust-stats', {
    params: { days },
  })
}


export interface ProactiveStats {
  scope: 'user'
  days: number
  total: number
  shown: number
  silent: number
  by_decision: Record<string, number>
}

export const getProactiveStats = (days = 7) => {
  return get<BaseResponse<ProactiveStats>>('/proactive-feed/stats', {
    params: { days },
  })
}


export const markAllFeedRead = (kind?: string) => {
  return post<BaseResponse<{ updated: number }>>('/proactive-feed/read-all', {
    body: kind ? { kind } : {},
  })
}
