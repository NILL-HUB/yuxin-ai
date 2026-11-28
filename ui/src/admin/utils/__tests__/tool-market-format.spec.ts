import { describe, expect, it } from 'vitest'
import {
  changeEntries,
  isSweepSummary,
  latestSyncOf,
  sweepSummaryCounts,
} from '../tool-market-format'

describe('tool-market-format · 同步状态', () => {
  it('latestSyncOf 取最近一次同步的来源', () => {
    const latest = latestSyncOf([
      { source: 'registry', last_synced_at: 100, last_error: 'timeout', item_count: 10 },
      { source: 'smithery', last_synced_at: 200, last_error: '', item_count: 5 },
    ])
    expect(latest).toEqual({
      source: 'smithery',
      syncedAt: 200,
      error: '',
      itemCount: 5,
    })
  })

  it('latestSyncOf 空来源返回 null', () => {
    expect(latestSyncOf([])).toBeNull()
    expect(latestSyncOf(null)).toBeNull()
  })

  it('latestSyncOf 保留最近一次的错误（便于页面显式告警）', () => {
    const latest = latestSyncOf([
      { source: 'registry', last_synced_at: 200, last_error: 'HTTP 429', item_count: 3 },
    ])
    expect(latest?.error).toBe('HTTP 429')
  })
})

describe('tool-market-format · 生命周期记录', () => {
  it('changeEntries 过滤空值但保留 0/false', () => {
    expect(
      changeEntries({
        idle_days: 90,
        success_rate: 0,
        enabled: false,
        reason: '',
        extra: null,
        missing: undefined,
      }),
    ).toEqual([
      { key: 'idle_days', value: 90 },
      { key: 'success_rate', value: 0 },
      { key: 'enabled', value: false },
    ])
  })

  it('changeEntries 空对象返回空数组', () => {
    expect(changeEntries(null)).toEqual([])
    expect(changeEntries({})).toEqual([])
  })

  it('isSweepSummary 只识别扫描汇总记录', () => {
    expect(isSweepSummary('tool_lifecycle.sweep_summary')).toBe(true)
    expect(isSweepSummary('tool_lifecycle.retired')).toBe(false)
  })

  it('sweepSummaryCounts 固定字段缺失按 0', () => {
    expect(sweepSummaryCounts({ catalog_stale: 2, usage_retired: 4 })).toEqual([
      { key: 'catalog_stale', value: 2 },
      { key: 'instances_disabled', value: 0 },
      { key: 'usage_warned', value: 0 },
      { key: 'usage_retired', value: 4 },
      { key: 'success_rate_flagged', value: 0 },
    ])
  })
})
