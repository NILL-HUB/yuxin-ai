import { describe, expect, it } from 'vitest'
import {
  normalizeXiaoyuMarkStatus,
  xiaoyuRingDash,
  xiaoyuShowsCore,
} from '../xiaoyu-mark'

describe('xiaoyu-mark：小钰玉环状态映射', () => {
  it('归一化各类卡片状态到五态', () => {
    expect(normalizeXiaoyuMarkStatus('queued')).toBe('pending')
    expect(normalizeXiaoyuMarkStatus('accepted')).toBe('pending')
    expect(normalizeXiaoyuMarkStatus('needs_attention')).toBe('pending')
    expect(normalizeXiaoyuMarkStatus('waiting_person')).toBe('pending')
    expect(normalizeXiaoyuMarkStatus('idle')).toBe('running')
    expect(normalizeXiaoyuMarkStatus('completed')).toBe('success')
    expect(normalizeXiaoyuMarkStatus('failed')).toBe('error')
    expect(normalizeXiaoyuMarkStatus('interrupted')).toBe('cancelled')
    expect(normalizeXiaoyuMarkStatus('lost')).toBe('cancelled')
    expect(normalizeXiaoyuMarkStatus(undefined)).toBe('pending')
    expect(normalizeXiaoyuMarkStatus('UNKNOWN_VALUE')).toBe('pending')
  })

  it('玉环描边随状态变化：完整/转动/缺口/虚线', () => {
    expect(xiaoyuRingDash('success')).toBe('0')
    expect(xiaoyuRingDash('running')).toBe('38 16')
    expect(xiaoyuRingDash('error')).toBe('13 4 13 4')
    expect(xiaoyuRingDash('pending')).toBe('2 3')
    expect(xiaoyuRingDash('cancelled')).toBe('6 4')
  })

  it('只有成事与等人显示中心点', () => {
    expect(xiaoyuShowsCore('success')).toBe(true)
    expect(xiaoyuShowsCore('pending')).toBe(true)
    expect(xiaoyuShowsCore('running')).toBe(false)
    expect(xiaoyuShowsCore('error')).toBe(false)
    expect(xiaoyuShowsCore('cancelled')).toBe(false)
  })
})
