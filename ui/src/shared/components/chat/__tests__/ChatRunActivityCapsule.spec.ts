import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ChatReasoningBlock from '@/shared/components/chat/ChatReasoningBlock.vue'
import ChatRunActivityCapsule from '@/shared/components/chat/ChatRunActivityCapsule.vue'
import type { ProgressEntry, RunActivity } from '@/shared/views/chat-progress'

const thoughtEntry = (text: string): ProgressEntry => ({
  key: 'k1',
  position: 0,
  payload: {
    event_id: 'e1',
    stage: 'thought',
    status: 'success',
    narration: { kind: 'thought', status: 'success', text },
  } as ProgressEntry['payload'],
})

const activity = (overrides: Partial<RunActivity> = {}): RunActivity => ({
  status: 'completed',
  durationSeconds: 83,
  stepCount: 8,
  toolCount: 5,
  summary: '已完成周报生成',
  ...overrides,
})

describe('ChatReasoningBlock', () => {
  it('思考中显示「思考中」，完成后显示用时', () => {
    const entry = thoughtEntry('先确认一下范围')
    const streaming = mount(ChatReasoningBlock, {
      props: { entries: [entry], streaming: true },
    })
    expect(streaming.text()).toContain('思考中')

    const done = mount(ChatReasoningBlock, {
      props: { entries: [entry], durationSeconds: 83 },
    })
    expect(done.text()).toContain('思考了 1分钟 23秒')
  })

  it('默认折叠，点击后展示思考正文', async () => {
    const wrapper = mount(ChatReasoningBlock, {
      props: { entries: [thoughtEntry('先确认一下范围')] },
    })
    expect(wrapper.find('.chat-reasoning__content').exists()).toBe(false)

    await wrapper.get('.chat-reasoning__trigger').trigger('click')

    expect(wrapper.find('.chat-reasoning__content').text()).toContain('先确认一下范围')
  })
})

describe('ChatRunActivityCapsule', () => {
  it('终态显示状态、用时、步数与摘要', () => {
    const wrapper = mount(ChatRunActivityCapsule, {
      props: { activity: activity(), expanded: false },
    })

    expect(wrapper.text()).toContain('已完成')
    expect(wrapper.text()).toContain('用时 1分钟 23秒')
    expect(wrapper.text()).toContain('8 步 · 5 个工具')
    expect(wrapper.text()).toContain('已完成周报生成')
  })

  it('点击切换展开/收起工作细节', async () => {
    const wrapper = mount(ChatRunActivityCapsule, {
      props: { activity: activity(), expanded: false },
    })

    await wrapper.get('[data-test="chat-activity"]').trigger('click')

    expect(wrapper.emitted('toggle')).toHaveLength(1)
  })

  it('失败/停止/执行中走对应状态样式', () => {
    const failed = mount(ChatRunActivityCapsule, {
      props: { activity: activity({ status: 'failed' }), expanded: false },
    })
    expect(failed.classes()).toContain('is-failed')

    const running = mount(ChatRunActivityCapsule, {
      props: { activity: activity({ status: 'running', durationSeconds: 0 }), expanded: true },
    })
    expect(running.text()).toContain('执行中')
    expect(running.text()).not.toContain('用时')
  })
})
