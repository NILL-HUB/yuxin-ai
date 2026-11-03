import { createI18n } from 'vue-i18n'
import { describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'

import ChatTurnNavigator from '../ChatTurnNavigator.vue'
import zhCN from '@/shared/i18n/messages/zh-CN'
import enUS from '@/shared/i18n/messages/en-US'

const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  fallbackLocale: 'en-US',
  messages: { 'zh-CN': zhCN, 'en-US': enUS },
})

const TooltipStub = {
  name: 'ATooltip',
  template: '<span class="tooltip-stub"><slot /><slot name="content" /></span>',
}

const items = [
  { key: 'a', previewText: '第一个问题', assistantPreview: '第一个回答' },
  { key: 'b', previewText: '第二个问题' },
  { key: 'c', previewText: '第三个问题' },
  { key: 'd', previewText: '第四个问题' },
]

const mountNav = (props: Record<string, unknown> = {}) =>
  mount(ChatTurnNavigator, {
    props: { items, activeIndex: 1, ...props },
    global: {
      plugins: [i18n],
      stubs: { 'a-tooltip': TooltipStub },
    },
  })

describe('ChatTurnNavigator', () => {
  it('hides itself until there are at least two turns', () => {
    const wrapper = mountNav({ items: items.slice(0, 1) })
    expect(wrapper.find('nav').exists()).toBe(false)
  })

  it('renders one jump target per turn with a human-readable label', () => {
    const wrapper = mountNav()
    const buttons = wrapper.findAll('.chat-turn-nav__item')

    expect(buttons).toHaveLength(items.length)
    expect(buttons[0]!.attributes('aria-label')).toBe('跳转到第 1 条用户消息')
    expect(wrapper.get('nav').attributes('aria-label')).toBe('消息导航')
  })

  it('marks the active turn and asks the host to scroll on click', async () => {
    const wrapper = mountNav()
    const buttons = wrapper.findAll('.chat-turn-nav__item')

    expect(buttons[1]!.attributes('aria-current')).toBe('location')
    expect(buttons[0]!.attributes('aria-current')).toBeUndefined()
    expect(buttons[1]!.get('.chat-turn-nav__bar').classes()).toContain('bg-text')
    expect(buttons[0]!.get('.chat-turn-nav__bar').classes()).toContain('bg-subtle')

    await buttons[2]!.trigger('click')
    expect(wrapper.emitted('jump')).toEqual([[2]])
  })

  it('expands bars by distance from the hovered turn (ZCode magnet effect)', async () => {
    const wrapper = mountNav()
    const buttons = wrapper.findAll('.chat-turn-nav__item')

    await buttons[1]!.trigger('pointerenter')

    const scaleOf = (index: number) =>
      (buttons[index]!.get('.chat-turn-nav__bar').element as HTMLElement).style.transform
    const opacityOf = (index: number) =>
      (buttons[index]!.get('.chat-turn-nav__bar').element as HTMLElement).style.opacity

    expect(scaleOf(1)).toBe('scaleX(2.6)')
    expect(scaleOf(2)).toBe('scaleX(1.7)')
    expect(scaleOf(3)).toBe('scaleX(1.25)')
    expect(scaleOf(0)).toBe('scaleX(1.7)')
    expect(opacityOf(1)).toBe('1')
    expect(opacityOf(3)).toBe('0.72')
  })

  it('restores the idle bars after the pointer leaves', async () => {
    vi.useFakeTimers()
    try {
      const wrapper = mountNav()
      const buttons = wrapper.findAll('.chat-turn-nav__item')

      await buttons[1]!.trigger('pointerenter')
      await wrapper.get('.chat-turn-nav__list').trigger('pointerleave')
      vi.advanceTimersByTime(100)
      await nextTick()

      expect((buttons[1]!.get('.chat-turn-nav__bar').element as HTMLElement).style.transform).toBe(
        'scaleX(1)',
      )
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows the user question and assistant answer preview in the tooltip', () => {
    const wrapper = mountNav()
    const previews = wrapper.findAll('.tooltip-stub')

    expect(previews[0]!.text()).toContain('第一个问题')
    expect(previews[0]!.text()).toContain('第一个回答')
    expect(previews[1]!.text()).toContain('第二个问题')
    expect(previews[1]!.text()).not.toContain('第一个回答')
  })
})
