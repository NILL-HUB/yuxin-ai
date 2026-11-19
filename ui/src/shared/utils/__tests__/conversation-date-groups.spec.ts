import { describe, expect, it } from 'vitest'

import {
  groupConversationsByDate,
  resolveConversationDateGroupKey,
} from '@/shared/utils/conversation-date-groups'

const NOW = new Date(2026, 10, 11, 17, 15, 0).getTime() // 2026-11-11 17:15 本地时间
const at = (conversationId: string, latest_message_at: number) => ({
  id: conversationId,
  latest_message_at,
})
const startOfDay = (daysAgo: number, hour = 9) => {
  const date = new Date(NOW)
  date.setDate(date.getDate() - daysAgo)
  date.setHours(hour, 0, 0, 0)
  return date.getTime()
}

describe('resolveConversationDateGroupKey', () => {
  it('按本地自然日归入今天/昨天/近7天/更早', () => {
    expect(resolveConversationDateGroupKey(startOfDay(0, 0) / 1000, NOW)).toBe('today')
    expect(resolveConversationDateGroupKey(startOfDay(1) / 1000, NOW)).toBe('yesterday')
    expect(resolveConversationDateGroupKey(startOfDay(2) / 1000, NOW)).toBe('last7Days')
    expect(resolveConversationDateGroupKey(startOfDay(7) / 1000, NOW)).toBe('last7Days')
    expect(resolveConversationDateGroupKey(startOfDay(8) / 1000, NOW)).toBe('earlier')
  })

  it('未来时间戳（本机时钟偏差）归入今天而不是被丢掉', () => {
    expect(resolveConversationDateGroupKey((NOW + 3 * 3600_000) / 1000, NOW)).toBe('today')
  })

  it('缺失/零值时间戳归入更早', () => {
    expect(resolveConversationDateGroupKey(0, NOW)).toBe('earlier')
    expect(resolveConversationDateGroupKey(Number.NaN, NOW)).toBe('earlier')
  })
})

describe('groupConversationsByDate', () => {
  it('空列表返回空分组', () => {
    expect(groupConversationsByDate([], NOW)).toEqual([])
  })

  it('跨分组按最近活跃倒序，且不返回空分组', () => {
    const groups = groupConversationsByDate(
      [
        at('older', startOfDay(30) / 1000),
        at('today-morning', startOfDay(0, 8) / 1000),
        at('yesterday', startOfDay(1) / 1000),
        at('today-latest', startOfDay(0, 16) / 1000),
        at('week', startOfDay(3) / 1000),
      ],
      NOW,
    )

    expect(groups.map((group) => group.key)).toEqual(['today', 'yesterday', 'last7Days', 'earlier'])
    expect(groups.map((group) => group.items.map((item) => item.id))).toEqual([
      ['today-latest', 'today-morning'],
      ['yesterday'],
      ['week'],
      ['older'],
    ])
  })

  it('同一秒内的会话保持入参顺序，避免重渲染跳动', () => {
    const sameTimestamp = startOfDay(0, 12) / 1000
    const groups = groupConversationsByDate(
      [at('first', sameTimestamp), at('second', sameTimestamp), at('third', sameTimestamp)],
      NOW,
    )

    expect(groups[0].items.map((item) => item.id)).toEqual(['first', 'second', 'third'])
  })
})
