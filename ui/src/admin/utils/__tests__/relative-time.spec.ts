import { describe, expect, it } from 'vitest'
import { relativeTimeLabel } from '../relative-time'

/** 后端风格的 naive UTC ISO（无时区后缀）。 */
const naiveIsoAgo = (ms: number): string =>
  new Date(Date.now() - ms).toISOString().replace('Z', '')

/** 假 i18n：返回「键 + 参数」以便断言选中的文案键。 */
const t = (key: string, named?: Record<string, unknown>): string =>
  named ? `${key}:${JSON.stringify(named)}` : key

describe('relativeTimeLabel', () => {
  it('空值返回 fallback', () => {
    expect(relativeTimeLabel(null, t)).toBe('')
    expect(relativeTimeLabel('', t, '—')).toBe('—')
  })

  it('按分钟/小时/天选择 common.relativeTime 文案', () => {
    expect(relativeTimeLabel(naiveIsoAgo(30 * 60000), t)).toContain(
      'common.relativeTime.minutesAgo',
    )
    expect(relativeTimeLabel(naiveIsoAgo(3 * 3600 * 1000), t)).toContain(
      'common.relativeTime.hoursAgo',
    )
    expect(relativeTimeLabel(naiveIsoAgo(2 * 24 * 3600 * 1000), t)).toContain(
      'common.relativeTime.daysAgo',
    )
  })

  it('一分钟内显示刚刚', () => {
    expect(relativeTimeLabel(naiveIsoAgo(10 * 1000), t)).toBe('common.relativeTime.justNow')
  })

  it('超过 30 天回落为「月-日 时:分」', () => {
    expect(relativeTimeLabel(naiveIsoAgo(40 * 24 * 3600 * 1000), t)).toMatch(
      /^\d{2}-\d{2} \d{2}:\d{2}$/,
    )
  })
})
