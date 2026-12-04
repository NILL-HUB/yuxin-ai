import { describe, expect, it } from 'vitest'

import { buildProgressTimeline, type ProgressEntry } from '../chat-progress'

const entry = (
  key: string,
  payload: Record<string, unknown>,
): ProgressEntry => ({ key, position: Number(key.replace(/\D/g, '')) || 0, payload: payload as never })

/**
 * 回归（2026-11-24 用户反馈）：叙述层与工具调用层分开渲染，同一批工具显示两份。
 * 时间线必须按发生顺序混排，工具只出现一次，连续同名工具合并计数。
 *
 * 2026-11-28 起 `kind=thought` 不再进时间线：思考走 ChatReasoningBlock 折叠块
 * （`extractReasoningEntries`），时间线只保留叙述（message/progress 等）与步骤。
 */
describe('buildProgressTimeline', () => {
  it('interleaves narration and steps in chronological order', () => {
    const items = buildProgressTimeline([
      entry('1', { stage: 'thought', status: 'running', narration: { kind: 'note', text: '先看素材' } }),
      entry('2', { stage: 'tool', status: 'success', tool_label: '查看知识库素材', narration: { kind: 'tool', status: 'success' } }),
      entry('3', { stage: 'tool', status: 'success', tool_label: '查看知识库素材', narration: { kind: 'tool', status: 'success' } }),
      entry('4', { stage: 'tool', status: 'success', tool_label: '申请补充工具', narration: { kind: 'tool', status: 'success' } }),
      entry('5', { stage: 'thought', status: 'success', narration: { kind: 'note', text: '素材够了' } }),
    ])

    expect(items.map((item) => item.type)).toEqual(['narration', 'step', 'step', 'narration'])
    expect(items[1]).toMatchObject({ repeat: 2 })
    expect(items[2]).toMatchObject({ repeat: 1 })
  })

  it('keeps thought narration out of the timeline', () => {
    const items = buildProgressTimeline([
      entry('1', { stage: 'thought', status: 'success', narration: { kind: 'thought', text: '先看素材' } }),
      entry('2', { stage: 'tool', status: 'success', tool_label: '查看知识库素材', narration: { kind: 'tool', status: 'success' } }),
    ])

    expect(items.map((item) => item.type)).toEqual(['step'])
  })

  it('does not emit tool narration as a second layer', () => {
    const items = buildProgressTimeline([
      entry('1', { stage: 'tool', status: 'success', tool_label: '查看知识库素材', narration: { kind: 'tool', status: 'success' } }),
    ])

    expect(items).toHaveLength(1)
    expect(items[0].type).toBe('step')
  })

  it('keeps plan at first position and updates the same plan in place', () => {
    const items = buildProgressTimeline([
      entry('1', { stage: 'plan', event_id: 'p1', status: 'running', steps: [{ text: '查资料', status: 'running' }] }),
      entry('2', { stage: 'tool', status: 'success', tool_label: '网页搜索', narration: { kind: 'tool' } }),
      entry('3', { stage: 'plan', event_id: 'p1', status: 'success', steps: [{ text: '查资料', status: 'completed' }] }),
    ])

    expect(items.map((item) => item.type)).toEqual(['plan', 'step'])
    expect(items[0].type === 'plan' && items[0].payload.steps?.[0].status).toBe('completed')
  })

  it('excludes agent-scoped progress from the main timeline', () => {
    const items = buildProgressTimeline([
      entry('1', { stage: 'tool', status: 'success', agent_id: 't1', tool_label: '子代理工具', narration: { kind: 'tool' } }),
    ])

    expect(items).toHaveLength(0)
  })
})
