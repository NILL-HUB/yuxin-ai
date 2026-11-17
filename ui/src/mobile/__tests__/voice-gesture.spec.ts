import { describe, expect, it } from 'vitest'
import { resolveVoiceGesture } from '@/mobile/voice-gesture'

describe('resolveVoiceGesture（语音手势）', () => {
  it('右滑超过 90px → 锁定持续收听', () => {
    expect(resolveVoiceGesture(120, 3)).toBe('lock')
    expect(resolveVoiceGesture(95, 0)).toBe('lock')
  })

  it('右滑不足 90px → 不切换（防误触）', () => {
    expect(resolveVoiceGesture(85, 0)).toBe('none')
    expect(resolveVoiceGesture(58, 2)).toBe('none')
  })

  it('左滑超过 90px → 实时对话', () => {
    expect(resolveVoiceGesture(-120, 2)).toBe('live')
    expect(resolveVoiceGesture(-95, 0)).toBe('live')
  })

  it('左滑不足 90px → 不切换', () => {
    expect(resolveVoiceGesture(-85, 1)).toBe('none')
  })

  it('上滑超过 80px → 取消', () => {
    expect(resolveVoiceGesture(5, -90)).toBe('cancel')
    expect(resolveVoiceGesture(40, -85)).toBe('cancel')
  })

  it('小幅抖动/斜向偏垂直 → 不触发', () => {
    expect(resolveVoiceGesture(10, 5)).toBe('none')
    expect(resolveVoiceGesture(45, 70)).toBe('none')
    expect(resolveVoiceGesture(80, -50)).toBe('none')
  })

  it('上滑优先于横向（纵向占优时）', () => {
    expect(resolveVoiceGesture(85, -90)).toBe('cancel')
    // 横向明显大于纵向时按横向处理（更符合手指意图）
    expect(resolveVoiceGesture(120, -85)).toBe('lock')
  })
})
