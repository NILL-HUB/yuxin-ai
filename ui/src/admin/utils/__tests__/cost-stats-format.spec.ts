import { describe, expect, it } from 'vitest'
import {
  countRangeDays,
  dateRangeToUnix,
  formatBucketLabel,
  formatCompactNumber,
  formatDate,
  formatNumber,
  formatPercent,
  formatUpdatedAt,
  localTzOffsetMinutes,
  parseDate,
  rangePresetToDates,
  summarizeTimeseries,
} from '../cost-stats-format'

const NOW = new Date(2026, 10, 26, 15, 30, 0) // 2026-11-26 15:30 本地时间

describe('cost-stats-format · 日期范围', () => {
  it('formatDate / parseDate 按本地日期往返，不受 UTC 解析影响', () => {
    expect(formatDate(new Date(2026, 0, 5))).toBe('2026-01-05')
    const parsed = parseDate('2026-01-05')
    expect(parsed.getFullYear()).toBe(2026)
    expect(parsed.getMonth()).toBe(0)
    expect(parsed.getDate()).toBe(5)
    expect(parsed.getHours()).toBe(0)
  })

  it('快捷区间：今天 / 近 7 天 / 近 30 天 / 本月', () => {
    expect(rangePresetToDates('today', NOW)).toEqual(['2026-11-26', '2026-11-26'])
    expect(rangePresetToDates('7d', NOW)).toEqual(['2026-11-20', '2026-11-26'])
    expect(rangePresetToDates('30d', NOW)).toEqual(['2026-10-28', '2026-11-26'])
    expect(rangePresetToDates('month', NOW)).toEqual(['2026-11-01', '2026-11-26'])
  })

  it('dateRangeToUnix 覆盖本地整日（00:00:00 ~ 23:59:59）', () => {
    const { start_at, end_at } = dateRangeToUnix(['2026-11-26', '2026-11-26'])
    expect(end_at - start_at).toBe(24 * 3600 - 1)
    // 起始时间戳按本地 00:00 的 UTC 秒计算
    expect(start_at).toBe(Math.floor(new Date(2026, 10, 26, 0, 0, 0).getTime() / 1000))
  })

  it('countRangeDays 含首尾天数', () => {
    expect(countRangeDays(['2026-11-26', '2026-11-26'])).toBe(1)
    expect(countRangeDays(['2026-11-20', '2026-11-26'])).toBe(7)
    // 非法/空范围按 1 天兜底，避免除零
    expect(countRangeDays([])).toBe(1)
  })

  it('localTzOffsetMinutes 与 Date 时区偏移方向一致（东区为正）', () => {
    expect(localTzOffsetMinutes(NOW)).toBe(-NOW.getTimezoneOffset())
  })
})

describe('cost-stats-format · 数字与百分比', () => {
  it('formatNumber 千分位且最多两位小数', () => {
    expect(formatNumber(1234567)).toBe('1,234,567')
    expect(formatNumber(12.345)).toBe('12.35')
    expect(formatNumber(Number.NaN)).toBe('0')
  })

  it('formatCompactNumber 过万缩写，万以下保留千分位', () => {
    expect(formatCompactNumber(9999, 'zh-CN')).toBe('9,999')
    expect(formatCompactNumber(12000, 'zh-CN')).toBe('1.2万')
    expect(formatCompactNumber(12000, 'en-US')).toBe('12K')
  })

  it('formatPercent 最多一位小数并去掉 .0', () => {
    expect(formatPercent(12)).toBe('12%')
    expect(formatPercent(12.34)).toBe('12.3%')
    expect(formatPercent(Number.NaN)).toBe('0%')
  })

  it('formatUpdatedAt 当天只显示时分，跨天带月日', () => {
    expect(formatUpdatedAt(new Date(2026, 10, 26, 9, 5), NOW)).toBe('09:05')
    expect(formatUpdatedAt(new Date(2026, 10, 25, 23, 59), NOW)).toBe('11-25 23:59')
  })
})

describe('cost-stats-format · 趋势结论', () => {
  const points = [
    { timestamp: 1000, total_credits: 10, request_count: 2 },
    { timestamp: 2000, total_credits: 30, request_count: 5 },
    { timestamp: 3000, total_credits: 20, request_count: 3 },
  ]

  it('summarizeTimeseries 汇总合计、均值与峰值桶', () => {
    const summary = summarizeTimeseries(points)
    expect(summary.totalCredits).toBe(60)
    expect(summary.totalRequests).toBe(10)
    expect(summary.avgCredits).toBe(20)
    expect(summary.peak?.timestamp).toBe(2000)
    expect(summary.peak?.total_credits).toBe(30)
  })

  it('summarizeTimeseries 空数据返回零值且 peak 为 null', () => {
    expect(summarizeTimeseries([])).toEqual({
      totalCredits: 0,
      totalRequests: 0,
      avgCredits: 0,
      peak: null,
    })
  })

  it('formatBucketLabel 按天只有月日，按小时带时分', () => {
    const ts = Math.floor(new Date(2026, 10, 26, 9, 0, 0).getTime() / 1000)
    expect(formatBucketLabel(ts, 'day')).toBe('11-26')
    expect(formatBucketLabel(ts, 'hour')).toBe('11-26 09:00')
  })
})
