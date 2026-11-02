import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'

import ChatCollapsibleCard from '../ChatCollapsibleCard.vue'

const mountCard = (props: Record<string, unknown> = {}) =>
  mount(ChatCollapsibleCard, {
    props: { title: '知识库检索', ...props },
    global: {
      stubs: {
        'icon-down': true,
      },
    },
  })

describe('ChatCollapsibleCard 耗时显示（会话框统一格式）', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('hides sub-100ms noise and keeps sub-second durations in seconds', () => {
    // 30ms 对用户没有信息量（会渲染成 0.03秒），直接不展示；450ms 仍有意义
    const wrapper = mountCard({ status: 'success', durationMs: 30 })
    expect(wrapper.find('.chat-card__duration').exists()).toBe(false)

    const wrapper450 = mountCard({ status: 'success', durationMs: 450 })
    expect(wrapper450.get('.chat-card__duration').text()).toBe('0.45秒')
  })

  it('renders completed durations in the shared hh:mm:ss style (no raw seconds)', () => {
    const wrapper = mountCard({ status: 'success', durationMs: 1325000 })

    expect(wrapper.get('.chat-card__duration').text()).toBe('22分5秒')
  })

  it('ticks a live timer while running without a server duration', async () => {
    vi.useFakeTimers()
    const wrapper = mountCard({ status: 'running' })

    expect(wrapper.get('.chat-card__duration').text()).toBe('0秒')

    await vi.advanceTimersByTimeAsync(3000)
    await nextTick()
    expect(wrapper.get('.chat-card__duration').text()).toBe('3秒')

    await wrapper.setProps({ status: 'success', durationMs: 5000 })
    expect(wrapper.get('.chat-card__duration').text()).toBe('5秒')
  })

  it('freezes the live reading when the step ends without a server duration', async () => {
    vi.useFakeTimers()
    const wrapper = mountCard({ status: 'running' })

    await vi.advanceTimersByTimeAsync(4000)
    await nextTick()

    await wrapper.setProps({ status: 'success' })
    expect(wrapper.get('.chat-card__duration').text()).toBe('4秒')

    await vi.advanceTimersByTimeAsync(3000)
    await nextTick()
    expect(wrapper.get('.chat-card__duration').text()).toBe('4秒')
  })

  it('shows no duration before the step starts', () => {
    const wrapper = mountCard({ status: 'pending' })

    expect(wrapper.find('.chat-card__duration').exists()).toBe(false)
  })
})
