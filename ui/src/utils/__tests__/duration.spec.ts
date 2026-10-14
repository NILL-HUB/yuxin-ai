import { describe, expect, it } from 'vitest'
import { formatDuration, formatLiveDuration, splitDuration } from '../duration'

const t = (key: string, named?: Record<string, unknown>) => {
  const unit = key.replace('common.duration.', '')
  if (unit === 'liveMinutesSeconds') {
    return `${named?.minutes ?? ''}分${named?.seconds ?? ''}秒`
  }
  const label = { seconds: '秒', minutes: '分钟', hours: '小时', days: '天', liveSeconds: '秒' }[unit] ?? unit
  return `${named?.value ?? ''}${label}`
}

describe('splitDuration', () => {
  it('keeps sub-minute values in seconds', () => {
    expect(splitDuration(0)).toEqual({ value: 0, unit: 'seconds' })
    expect(splitDuration(18.163)).toEqual({ value: 18.16, unit: 'seconds' })
    expect(splitDuration(59.9)).toEqual({ value: 59.9, unit: 'seconds' })
  })

  it('rolls over to whole minutes at 60s (floor, never 0)', () => {
    expect(splitDuration(60)).toEqual({ value: 1, unit: 'minutes' })
    expect(splitDuration(119)).toEqual({ value: 1, unit: 'minutes' })
    expect(splitDuration(120)).toEqual({ value: 2, unit: 'minutes' })
    expect(splitDuration(3599)).toEqual({ value: 59, unit: 'minutes' })
  })

  it('rolls over to hours and days', () => {
    expect(splitDuration(3600)).toEqual({ value: 1, unit: 'hours' })
    expect(splitDuration(7200)).toEqual({ value: 2, unit: 'hours' })
    expect(splitDuration(86399)).toEqual({ value: 23, unit: 'hours' })
    expect(splitDuration(86400)).toEqual({ value: 1, unit: 'days' })
    expect(splitDuration(200000)).toEqual({ value: 2, unit: 'days' })
  })

  it('treats invalid input as zero seconds', () => {
    expect(splitDuration(Number.NaN)).toEqual({ value: 0, unit: 'seconds' })
    expect(splitDuration(-5)).toEqual({ value: 0, unit: 'seconds' })
  })
})

describe('formatDuration', () => {
  it('renders readable units instead of a bare "s" suffix', () => {
    expect(formatDuration(18.163, t)).toBe('18.16秒')
    expect(formatDuration(60, t)).toBe('1分钟')
    expect(formatDuration(3725.18, t)).toBe('1小时')
    expect(formatDuration(172800, t)).toBe('2天')
  })
})

describe('formatLiveDuration', () => {
  it('ticks in whole seconds under one minute', () => {
    expect(formatLiveDuration(0, t)).toBe('0秒')
    expect(formatLiveDuration(1, t)).toBe('1秒')
    expect(formatLiveDuration(12.9, t)).toBe('12秒')
    expect(formatLiveDuration(59, t)).toBe('59秒')
  })

  it('keeps second-level motion after one minute (minutes + seconds)', () => {
    expect(formatLiveDuration(60, t)).toBe('1分0秒')
    expect(formatLiveDuration(83, t)).toBe('1分23秒')
    expect(formatLiveDuration(3599, t)).toBe('59分59秒')
  })

  it('falls back to the static segment form for hour-scale runs', () => {
    expect(formatLiveDuration(3600, t)).toBe('1小时')
    expect(formatLiveDuration(3725, t)).toBe('1小时')
  })

  it('treats invalid input as zero seconds', () => {
    expect(formatLiveDuration(Number.NaN, t)).toBe('0秒')
    expect(formatLiveDuration(-5, t)).toBe('0秒')
  })
})
