/**
 * 会话日期分组（用户端会话列表的单一权威口径）。
 *
 * 输入是 `/conversations/recent` 的数组（按 `latest_message_at` 秒级时间戳），
 * 输出按「最近活跃」倒序、再按自然日切成的分组：
 *
 * - `today`      今天（含未来时间戳：本机时钟偏差时仍归入今天，避免消失）
 * - `yesterday`  昨天
 * - `last7Days`  最近 7 天（不含今天/昨天）
 * - `earlier`    更早
 *
 * 口径与移动端 `MobileSessions.vue` 的时间分区一致，桌面端侧边栏与
 * 最近对话弹窗共用本工具，避免两处各写一套阈值与排序。
 */

export type ConversationDateGroupKey = 'today' | 'yesterday' | 'last7Days' | 'earlier'

export const CONVERSATION_DATE_GROUP_KEYS: readonly ConversationDateGroupKey[] = [
  'today',
  'yesterday',
  'last7Days',
  'earlier',
] as const

export type ConversationDateGroup<T> = {
  key: ConversationDateGroupKey
  items: T[]
}

type DatedConversation = { latest_message_at: number }

const DAY_MS = 86_400_000

/** 取某个时间戳所在自然日的 0 点（本地时区），用日界差值避免跨 DST 的小时误差。 */
const startOfLocalDay = (timestampMs: number): number => {
  const date = new Date(timestampMs)
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
}

/** 单条会话归入哪个日期分组。 */
export const resolveConversationDateGroupKey = (
  latestMessageAt: number,
  nowMs: number = Date.now(),
): ConversationDateGroupKey => {
  const itemMs = latestMessageAt > 0 ? latestMessageAt * 1000 : 0
  if (!itemMs) return 'earlier'

  const todayStart = startOfLocalDay(nowMs)
  const dayDiff = Math.round((todayStart - startOfLocalDay(itemMs)) / DAY_MS)

  if (dayDiff <= 0) return 'today'
  if (dayDiff === 1) return 'yesterday'
  if (dayDiff <= 7) return 'last7Days'
  return 'earlier'
}

/**
 * 按最近活跃倒序排序并切成日期分组（空分组不返回，分组顺序固定）。
 *
 * 排序在分组之前完成：同一分组内也是「最近活跃的在上」，分组之间同样
 * 按时间从新到旧，因此整个列表天然满足「最近活跃的会话显示在最上面」。
 */
export const groupConversationsByDate = <T extends DatedConversation>(
  conversations: readonly T[],
  nowMs: number = Date.now(),
): ConversationDateGroup<T>[] => {
  const sorted = conversations
    .map((conversation, index) => ({ conversation, index }))
    .sort((left, right) => {
      const delta = right.conversation.latest_message_at - left.conversation.latest_message_at
      // 时间相同时保持入参顺序，避免同一秒内的会话在重渲染时跳动
      return delta !== 0 ? delta : left.index - right.index
    })
    .map((entry) => entry.conversation)

  const buckets: Record<ConversationDateGroupKey, T[]> = {
    today: [],
    yesterday: [],
    last7Days: [],
    earlier: [],
  }
  for (const conversation of sorted) {
    const key = resolveConversationDateGroupKey(conversation.latest_message_at, nowMs)
    buckets[key].push(conversation)
  }

  return CONVERSATION_DATE_GROUP_KEYS.filter((key) => buckets[key].length > 0).map((key) => ({
    key,
    items: buckets[key],
  }))
}
