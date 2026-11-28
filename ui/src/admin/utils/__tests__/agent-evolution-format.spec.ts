import { describe, expect, it } from 'vitest'
import type { AgentEvolutionItem } from '@/shared/services/admin-agent-evolution'
import {
  matchesEvolutionFilter,
  matchesEvolutionQuery,
  resolveRateOf,
  summarizeEvolution,
} from '../agent-evolution-format'
import { parseNaiveUtcMs, relativePartsFromIso as relativeTimeParts } from '../relative-time'

const makeItem = (overrides: Partial<AgentEvolutionItem> = {}): AgentEvolutionItem => ({
  signature: '帮我剪一条 30 秒的短视频',
  category: '视频创作',
  app_id: 'app-1',
  app_name: '短视频创作',
  status: 'published',
  managed: true,
  sample_count: 12,
  evolution_count: 2,
  last_evolved_at: '2026-11-20T02:00:00',
  last_error: '',
  episodes: 30,
  used_episodes: 8,
  resolved: 18,
  failed: 2,
  ...overrides,
})

describe('agent-evolution-format · 解决率', () => {
  it('resolveRateOf 按成功/(成功+失败) 计算并保留一位小数', () => {
    expect(resolveRateOf(18, 2)).toBe(90)
    expect(resolveRateOf(1, 2)).toBe(33.3)
  })

  it('resolveRateOf 无样本返回 null', () => {
    expect(resolveRateOf(0, 0)).toBeNull()
    expect(resolveRateOf(Number.NaN, 0)).toBeNull()
  })
})

describe('agent-evolution-format · 汇总', () => {
  it('summarizeEvolution 汇总沉淀/发布/样本/进化/解决率与最近进化时间', () => {
    const summary = summarizeEvolution([
      makeItem(),
      makeItem({
        signature: '查一下今天的 AI 新闻',
        app_id: 'app-2',
        app_name: 'AI 新闻',
        status: 'draft',
        evolution_count: 1,
        last_evolved_at: '2026-11-24T08:00:00',
        episodes: 10,
        resolved: 4,
        failed: 4,
      }),
      makeItem({
        signature: '帮我记账',
        app_id: '',
        app_name: '',
        status: '',
        evolution_count: 0,
        last_evolved_at: null,
        episodes: 5,
        resolved: 0,
        failed: 0,
      }),
    ])
    expect(summary.managed).toBe(3)
    expect(summary.published).toBe(1)
    expect(summary.episodes).toBe(45)
    expect(summary.evolutions).toBe(3)
    expect(summary.resolved).toBe(22)
    expect(summary.failed).toBe(6)
    expect(summary.resolveRate).toBe(78.6)
    expect(summary.latestEvolvedAt).toBe('2026-11-24T08:00:00')
  })

  it('summarizeEvolution 空列表返回零值且无解决率', () => {
    expect(summarizeEvolution([])).toEqual({
      managed: 0,
      published: 0,
      episodes: 0,
      evolutions: 0,
      resolved: 0,
      failed: 0,
      resolveRate: null,
      latestEvolvedAt: null,
    })
  })
})

describe('agent-evolution-format · 时间', () => {
  it('parseNaiveUtcMs 把无时区后缀的时间按 UTC 解析', () => {
    expect(parseNaiveUtcMs('2026-11-20T02:00:00')).toBe(Date.UTC(2026, 10, 20, 2, 0, 0))
    expect(parseNaiveUtcMs('2026-11-20T02:00:00Z')).toBe(Date.UTC(2026, 10, 20, 2, 0, 0))
    expect(parseNaiveUtcMs('')).toBeNull()
    expect(parseNaiveUtcMs('not-a-date')).toBeNull()
  })

  it('relativeTimeParts 按分钟/小时/天分段，超过 30 天回日期', () => {
    const now = Date.UTC(2026, 10, 26, 12, 0, 0)
    expect(relativeTimeParts('2026-11-26T11:59:40', now)).toEqual({ unit: 'now' })
    expect(relativeTimeParts('2026-11-26T11:30:00', now)).toEqual({ unit: 'minute', value: 30 })
    expect(relativeTimeParts('2026-11-26T09:00:00', now)).toEqual({ unit: 'hour', value: 3 })
    expect(relativeTimeParts('2026-11-24T12:00:00', now)).toEqual({ unit: 'day', value: 2 })
    expect(relativeTimeParts('2026-10-01T12:00:00', now)).toEqual({
      unit: 'date',
      value: Date.UTC(2026, 9, 1, 12, 0, 0),
    })
    expect(relativeTimeParts(null, now)).toBeNull()
  })
})

describe('agent-evolution-format · 筛选与搜索', () => {
  it('matchesEvolutionFilter 按发布状态与异常筛选', () => {
    const published = makeItem()
    const draft = makeItem({ status: 'draft' })
    const error = makeItem({ last_error: 'prompt 生成失败' })
    expect(matchesEvolutionFilter(published, 'all')).toBe(true)
    expect(matchesEvolutionFilter(published, 'published')).toBe(true)
    expect(matchesEvolutionFilter(draft, 'published')).toBe(false)
    expect(matchesEvolutionFilter(draft, 'draft')).toBe(true)
    expect(matchesEvolutionFilter(error, 'error')).toBe(true)
    expect(matchesEvolutionFilter(published, 'error')).toBe(false)
  })

  it('matchesEvolutionQuery 命中 App 名/签名/分类，大小写不敏感', () => {
    const item = makeItem()
    expect(matchesEvolutionQuery(item, '')).toBe(true)
    expect(matchesEvolutionQuery(item, '短视频')).toBe(true)
    expect(matchesEvolutionQuery(item, '视频创作')).toBe(true)
    expect(matchesEvolutionQuery(item, '不存在的关键词')).toBe(false)
  })
})
