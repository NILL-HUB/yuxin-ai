import { describe, expect, it } from 'vitest'
import { formatDuration, formatMilliseconds } from '../duration'

// 模拟 i18n 插值（键 → 文案）；需覆盖全部 common.duration.* 键。
const t = (key: string, named: Record<string, unknown> = {}) => {
  const unit = key.replace('common.duration.', '')
  const value = named.value ?? ''
  switch (unit) {
    case 'seconds':
      return `${value}秒`
    case 'milliseconds':
      return `${value}毫秒`
    case 'minutes':
      return `${value}分`
    case 'minutesSeconds':
      return `${named.minutes}分${named.seconds}秒`
    case 'hours':
      return `${value}小时`
    case 'hoursMinutes':
      return `${named.hours}小时${named.minutes}分`
    case 'hoursMinutesSeconds':
      return `${named.hours}小时${named.minutes}分${named.seconds}秒`
    case 'days':
      return `${value}天`
    case 'daysHours':
      return `${named.days}天${named.hours}小时`
    default:
      return unit
  }
}

describe('formatDuration（会话框统一耗时格式：时分秒、零换算）', () => {
  it('renders sub-second values with two decimals（毫秒收束进秒：30ms → 0.03秒）', () => {
    expect(formatDuration(0.03, t)).toBe('0.03秒')
    expect(formatDuration(0.45, t)).toBe('0.45秒')
    expect(formatDuration(0.996, t)).toBe('1秒')
  })

  it('renders whole seconds under one minute', () => {
    expect(formatDuration(0, t)).toBe('0秒')
    expect(formatDuration(1, t)).toBe('1秒')
    expect(formatDuration(18.163, t)).toBe('18秒')
    expect(formatDuration(59, t)).toBe('59秒')
  })

  it('renders minutes + seconds from one minute up（不截断为整分钟）', () => {
    expect(formatDuration(60, t)).toBe('1分')
    expect(formatDuration(65, t)).toBe('1分5秒')
    expect(formatDuration(1325, t)).toBe('22分5秒')
    expect(formatDuration(3599, t)).toBe('59分59秒')
  })

  it('renders hours + minutes + seconds from one hour up', () => {
    expect(formatDuration(3600, t)).toBe('1小时')
    expect(formatDuration(3660, t)).toBe('1小时1分')
    expect(formatDuration(3615, t)).toBe('1小时0分15秒')
    expect(formatDuration(3725, t)).toBe('1小时2分5秒')
  })

  it('renders days + hours at day scale', () => {
    expect(formatDuration(86400, t)).toBe('1天')
    expect(formatDuration(90000, t)).toBe('1天1小时')
    expect(formatDuration(172800, t)).toBe('2天')
  })

  it('treats invalid input as zero seconds', () => {
    expect(formatDuration(Number.NaN, t)).toBe('0秒')
    expect(formatDuration(-5, t)).toBe('0秒')
  })
})

describe('formatMilliseconds（毫秒源入口，收束进秒体系）', () => {
  it('collapses milliseconds into the seconds system', () => {
    expect(formatMilliseconds(30, t)).toBe('0.03秒')
    expect(formatMilliseconds(850, t)).toBe('0.85秒')
    expect(formatMilliseconds(1325, t)).toBe('1秒')
    expect(formatMilliseconds(65000, t)).toBe('1分5秒')
  })
})
