import { describe, expect, it } from 'vitest'
import { normalizeMemoryClarifyPrompt } from '../memory-clarify'

describe('normalizeMemoryClarifyPrompt', () => {
  it('keeps two valid options and carries the original query', () => {
    const out = normalizeMemoryClarifyPrompt({
      reason: 'ambiguous_query',
      query: '这样搭配着行吗',
      options: [
        { id: 'A', label: ' 燕麦拿铁 ' },
        { id: 'B', label: '水煮蛋' },
      ],
    })
    expect(out).toEqual({
      reason: 'ambiguous_query',
      query: '这样搭配着行吗',
      options: [
        { id: 'A', label: '燕麦拿铁' },
        { id: 'B', label: '水煮蛋' },
      ],
    })
  })

  it('returns null when fewer than two usable options', () => {
    expect(normalizeMemoryClarifyPrompt({ options: [{ label: 'only' }] })).toBeNull()
    expect(normalizeMemoryClarifyPrompt({ options: [] })).toBeNull()
    expect(normalizeMemoryClarifyPrompt({})).toBeNull()
  })

  it('auto-assigns ids when missing', () => {
    const out = normalizeMemoryClarifyPrompt({ options: [{ label: 'x' }, { label: 'y' }] })
    expect(out?.options.map((o) => o.id)).toEqual(['A', 'B'])
  })
})
