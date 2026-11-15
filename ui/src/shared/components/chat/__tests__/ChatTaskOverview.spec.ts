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
    // 只保留人话：不再播报工具/帮手数量
    expect(wrapper.text()).toContain('还在弄，稍等')
    expect(wrapper.text()).toContain('进度 1/2')
    expect(wrapper.text()).not.toContain('个工具')
    expect(wrapper.text()).not.toContain('个帮手')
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
    expect(wrapper.text()).toContain('有 1 步没成，我在换办法')
  })


  it('renders nothing for a single successful tool (no redundant 做完了)', () => {
    // 2026-11-15 浏览器实测：只调了一次屏幕快照，过程区已写「完成 | 截屏」，
    // 总览再播一句「做完了」就是重复噪音。
    const wrapper = mount(ChatTaskOverview, {
      props: {
        entries: [
          entry({ stage: 'tool', status: 'success', event_id: 't1', tool_label: '截屏' }, 0),
        ],
      },
    })
    expect(wrapper.find('[data-test="chat-task-overview"]').exists()).toBe(false)
  })

  it('renders nothing for multiple successful tools without a plan', () => {
    const wrapper = mount(ChatTaskOverview, {
      props: {
        entries: [
          entry({ stage: 'tool', status: 'success', event_id: 't1', tool_label: '截屏' }, 0),
          entry({ stage: 'tool', status: 'success', event_id: 't2', tool_label: '屏幕快照' }, 1),
        ],
      },
    })
    expect(wrapper.find('[data-test="chat-task-overview"]').exists()).toBe(false)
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
