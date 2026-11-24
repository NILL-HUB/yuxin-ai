import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'

import ChatNarration from '../chat/ChatNarration.vue'

const entry = (id: string, tool: string, summary = '') => ({
  key: id,
  payload: {
    event_id: id,
    stage: 'tool',
    status: 'success',
    narration: { kind: 'tool', status: 'success', tool_label: tool, summary },
  },
})

/**
 * 回归（2026-11-24 截图）：一次素材盘点产生 30 次「查看知识库素材」，
 * 过程区展开后逐条铺 30 行；折叠态则把它们拼成一条超长的「查看知识库素材；…」。
 * 现在同名紧邻工具折叠为一条并标 ×N，展开态同样使用合并结果。
 */
describe('ChatNarration.vue', () => {
  it('collapses repeated same-tool lines into one counted line', () => {
    const entries = Array.from({ length: 30 }, (_, index) =>
      entry(`t${index}`, '查看知识库素材'),
    )
    const wrapper = mount(ChatNarration, { props: { entries } })

    expect(wrapper.text()).toContain('查看知识库素材 ×30')
    // 折叠态不出现 30 条独立行
    expect(wrapper.findAll('.chat-narration__line').length).toBe(1)
  })

  it('keeps the merge when expanded (no repeated raw rows)', async () => {
    const entries = Array.from({ length: 30 }, (_, index) =>
      entry(`t${index}`, '查看知识库素材'),
    )
    const wrapper = mount(ChatNarration, { props: { entries } })

    const toggle = wrapper.find('.chat-narration__toggle')
    if (toggle.exists()) {
      await toggle.trigger('click')
      await nextTick()
      expect(wrapper.findAll('.chat-narration__line').length).toBe(1)
      expect(wrapper.text()).toContain('×30')
    }
  })

  it('shows a single call without a count suffix', () => {
    const wrapper = mount(ChatNarration, { props: { entries: [entry('t1', '查看知识库素材')] } })

    expect(wrapper.text()).toContain('查看知识库素材')
    expect(wrapper.text()).not.toContain('×1')
  })
})

/**
 * 回归（2026-11-25 用户反馈）：多轮任务里只有「有模型前言/摘要」的那一轮能显示，
 * 其余轮次整条被丢弃 → 用户看不到「干一段、汇报一句、再干一段」的过程。
 * 现在：无文本但有下一步工具时，显示动作句「接下来用 X」。
 */
describe('ChatNarration 叙述不丢轮次', () => {
  const thoughtEntry = (id: string, payload: Record<string, unknown>) => ({
    key: id,
    payload: {
      event_id: id,
      stage: 'thought',
      status: 'success',
      narration: { kind: 'thought', status: 'success', ...payload },
    },
  })

  it('无文本但有工具计划时显示「接下来用 X」', () => {
    const wrapper = mount(ChatNarration, {
      props: { entries: [thoughtEntry('p1', { text: '', tool_label: '网页搜索' })] },
    })
    expect(wrapper.text()).toContain('接下来用 网页搜索')
  })

  it('既无文本也无工具计划时保持静默（不显示空话）', () => {
    const wrapper = mount(ChatNarration, {
      props: { entries: [thoughtEntry('p2', { text: '' })] },
    })
    expect(wrapper.findAll('.chat-narration__line').length).toBe(0)
  })

  it('多轮叙述各占一行（event_id 不同不合并）', () => {
    const wrapper = mount(ChatNarration, {
      props: {
        entries: [
          thoughtEntry('a', { text: '先看看有没有模板' }),
          thoughtEntry('b', { text: '', tool_label: '网页搜索' }),
          thoughtEntry('c', { text: '资料齐了，开始写正文' }),
        ],
      },
    })
    const text = wrapper.text()
    expect(text).toContain('先看看有没有模板')
    expect(text).toContain('接下来用 网页搜索')
    expect(text).toContain('资料齐了，开始写正文')
  })
})
