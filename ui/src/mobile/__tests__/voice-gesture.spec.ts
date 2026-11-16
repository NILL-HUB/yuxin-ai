import { describe, expect, it } from 'vitest'
import { resolveVoiceGesture } from '@/mobile/voice-gesture'

describe('resolveVoiceGesture（语音手势）', () => {
  it('右滑超过阈值 → 锁定持续收听', () => {
    expect(resolveVoiceGesture(120, 3)).toBe('lock')
    expect(resolveVoiceGesture(61, 0)).toBe('lock')
  })

  it('左滑超过阈值 → 实时对话', () => {
    expect(resolveVoiceGesture(-120, 2)).toBe('live')
    expect(resolveVoiceGesture(-61, 0)).toBe('live')
  })

  it('上滑超过阈值 → 取消', () => {
    expect(resolveVoiceGesture(5, -90)).toBe('cancel')
    expect(resolveVoiceGesture(40, -80)).toBe('cancel')
  })

  it('小幅抖动/斜向偏垂直 → 不触发', () => {
    expect(resolveVoiceGesture(10, 5)).toBe('none')
    expect(resolveVoiceGesture(58, 2)).toBe('none')
    expect(resolveVoiceGesture(45, 70)).toBe('none')
  })

  it('上滑优先于横向（同时超过阈值时）', () => {
    expect(resolveVoiceGesture(80, -90)).toBe('cancel')
  })
})
