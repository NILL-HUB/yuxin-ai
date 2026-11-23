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
