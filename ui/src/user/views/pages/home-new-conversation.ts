import type { LocationQuery, LocationQueryRaw } from 'vue-router'

export const HOME_NEW_CONVERSATION_QUERY_KEY = 'new_conversation'

export const buildHomeNewConversationQuery = (
  timestamp: number = Date.now(),
): Record<string, string> => ({
  [HOME_NEW_CONVERSATION_QUERY_KEY]: String(timestamp),
})

export const normalizeHomeNewConversationToken = (value: unknown): string => {
  const rawValue = Array.isArray(value) ? value[0] : value
  return String(rawValue || '').trim()
}

export const hasHomeNewConversationQuery = (query: LocationQuery): boolean => {
  return normalizeHomeNewConversationToken(query[HOME_NEW_CONVERSATION_QUERY_KEY]) !== ''
}

export const stripHomeNewConversationQuery = (
  query: LocationQuery,
): LocationQueryRaw => {
  const nextQuery: LocationQueryRaw = { ...query }
  delete nextQuery[HOME_NEW_CONVERSATION_QUERY_KEY]
  delete nextQuery.conversation_id
  return nextQuery
}

/**
 * 只摘掉「新建会话」标记，保留 conversation_id。
 *
 * 用于「开始处理新建请求时先摘参数」：清空动作是异步的（停止旧轮次/删空会话），
 * 期间用户可能已经发出新消息并同步了 conversation_id；若此时仍用
 * `stripHomeNewConversationQuery` 会把新会话 id 一起删掉，路由回退后界面又回到
 * 欢迎态（2026-11-22 浏览器实测的「发完消息卡在正在思考」根因之一）。
 */
export const removeHomeNewConversationQuery = (
  query: LocationQuery,
): LocationQueryRaw => {
  const nextQuery: LocationQueryRaw = { ...query }
  delete nextQuery[HOME_NEW_CONVERSATION_QUERY_KEY]
  return nextQuery
}

export type ShouldSkipHomeConversationDeleteInput = {
  allowSkip: boolean
  hasCompletedInitialHomeLoad: boolean
  messagesLength: number
  selectedConversationId: string
  isStreamingResponse: boolean
}

export const shouldSkipHomeConversationDelete = ({
  allowSkip,
  hasCompletedInitialHomeLoad,
  messagesLength,
  selectedConversationId,
  isStreamingResponse,
}: ShouldSkipHomeConversationDeleteInput): boolean => {
  return (
    allowSkip &&
    hasCompletedInitialHomeLoad &&
    messagesLength <= 0 &&
    normalizeHomeNewConversationToken(selectedConversationId) === '' &&
    !isStreamingResponse
  )
}
