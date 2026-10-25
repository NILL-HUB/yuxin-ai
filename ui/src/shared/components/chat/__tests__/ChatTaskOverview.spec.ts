import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ChatTaskOverview from '@/shared/components/chat/ChatTaskOverview.vue'
import type { ProgressEntry } from '@/shared/views/chat-progress'

const entry = (payload: Record<string, unknown>, position = 0): ProgressEntry => ({
  key: String(payload.event_id || `k-${position}`),
  position,
  payload: payload as ProgressEntry['payload'],
})

describe('ChatTaskOverview', () => {
  it('summarizes running tools, running subagents and plan progress', () => {
    const wrapper = mount(ChatTaskOverview, {
      props: {
        entries: [
          entry(
            {
              stage: 'plan',
              status: 'running',
              event_id: 'p1',
              steps: [
                { text: '查资料', status: 'success' },
                { text: '写报告', status: 'in_progress' },
              ],
            },
            0,
          ),
          entry({ stage: 'tool', status: 'running', event_id: 't1', tool_label: '本机终端' }, 1),
          entry(
            { stage: 'agent', status: 'running', event_id: 'a1', agent_id: 'x', agent_name: '资料检索' },
            2,
          ),
        ],
      },
    })
    expect(wrapper.text()).toContain('我正在帮你处理')
    expect(wrapper.text()).toContain('正在用 1 个工具')
    expect(wrapper.text()).toContain('1 个帮手在并行处理')
    expect(wrapper.text()).toContain('已完成 1/2 步')
  })

  it('summarizes finished tasks with failures', () => {
    const wrapper = mount(ChatTaskOverview, {
      props: {
        entries: [
          entry({ stage: 'tool', status: 'success', event_id: 't1', tool_label: '本机终端' }, 0),
          entry({ stage: 'tool', status: 'error', event_id: 't2', tool_label: '浏览器操作' }, 1),
        ],
      },
    })
    expect(wrapper.text()).toContain('处理完了')
    expect(wrapper.text()).toContain('有 1 项没成功')
  })


  it('renders nothing when only memory/thought narration exists', () => {
    const wrapper = mount(ChatTaskOverview, {
      props: {
        entries: [
          entry(
            {
              stage: 'memory',
              status: 'success',
              event_id: 'm1',
              narration: { kind: 'memory', status: 'success', memory_items: ['偏好用终端'] },
            },
            0,
          ),
          entry(
            {
              stage: 'thought',
              status: 'success',
              event_id: 't1',
              narration: { kind: 'thought', status: 'success', text: '先确认偏好' },
            },
            1,
          ),
        ],
      },
    })
    expect(wrapper.find('[data-test="chat-task-overview"]').exists()).toBe(false)
  })

  it('renders nothing when there is no progress', () => {
    const wrapper = mount(ChatTaskOverview, { props: { entries: [] } })
    expect(wrapper.find('[data-test="chat-task-overview"]').exists()).toBe(false)
  })
})
