import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ChatTaskDetail from '../chat/ChatTaskDetail.vue'

const mountDetail = (detail: Record<string, unknown> | null) =>
  mount(ChatTaskDetail, { props: { detail } })

/**
 * 回归（2026-11-24 组件截图）：任务详情此前用 `<p white-space:pre-wrap>` 输出纯文本，
 * Markdown 表格/标题/加粗全部显示为原始符号；completed 任务还只能看到 500 字预览。
 */
describe('ChatTaskDetail.vue', () => {
  it('renders markdown tables/bold instead of raw symbols', () => {
    const wrapper = mountDetail({
      task: { agent_name: '短视频创作', status: 'completed', summary: '出片草稿' },
      result:
        '## 一、现状清点表\n\n| 素材名 | 时长 |\n| --- | --- |\n| a.mp4 | 11.2s |\n\n**12 条视频全部是 9:16 竖屏**',
    })

    expect(wrapper.find('table').exists()).toBe(true)
    expect(wrapper.findAll('th').length).toBe(2)
    expect(wrapper.find('strong').exists()).toBe(true)
    // 不应再出现原始 Markdown 符号
    expect(wrapper.text()).not.toContain('| --- |')
    expect(wrapper.text()).not.toContain('## 一、现状清点表')
    // 全文（不是 500 字预览）
    expect(wrapper.find('[data-test="chat-task-result"]').exists()).toBe(true)
  })

  it('renders sub-conversation answers as markdown', () => {
    const wrapper = mountDetail({
      task: { agent_name: '素材库管家', status: 'completed', summary: '' },
      messages: [{ id: 'm1', query: '盘点素材', answer: '**共 17 项**' }],
    })

    const message = wrapper.get('[data-test="chat-task-message"]')
    expect(message.find('strong').text()).toBe('共 17 项')
  })

  it('shows a readable empty state when the task has no records', () => {
    const wrapper = mountDetail({
      task: { agent_name: '短视频创作', status: 'completed', summary: '摘要' },
    })

    expect(wrapper.text()).toContain('没有更多记录')
  })
})
