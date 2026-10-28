import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import MobileNotifications from '../MobileNotifications.vue'
import type { ToolConfirmation } from '@/shared/models/tool-confirmation'

const mocks = vi.hoisted(() => ({
  getToolConfirmations: vi.fn(),
  push: vi.fn(),
}))

vi.mock('@/shared/services/tool-confirmation', () => ({
  getToolConfirmations: mocks.getToolConfirmations,
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.push }),
}))

const item: ToolConfirmation = {
  id: 'c-1',
  tool_name: 'Bash',
  risk_level: 'medium',
  tool_input: {},
  status: 'pending',
  spent_credits: 0,
  reason: '需要在本机执行脚本',
  execution_summary: '- 第一步\n- 第二步',
  created_at: '2026-10-01 10:00:00',
  updated_at: '2026-10-01 10:00:00',
}

const stubs = {
  'icon-check-circle': { template: '<i />' },
  'icon-refresh': { template: '<i />' },
  'icon-menu': { template: '<i />' },
  'icon-notification': { template: '<i />' },
}

const mountPage = async () => {
  mocks.getToolConfirmations.mockResolvedValue({ items: [item], total: 1 })
  const wrapper = mount(MobileNotifications, { global: { stubs } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('MobileNotifications', () => {
  it('renders each notification as a focusable container, not a button wrapping blocks', async () => {
    const wrapper = await mountPage()

    // 摘要由 PlainTextBlock（块级 div）渲染，外层不能再是 <button>
    expect(wrapper.find('button.m-notify').exists()).toBe(false)
    const card = wrapper.get('.m-notify')
    expect(card.attributes('role')).toBe('button')
    expect(card.attributes('tabindex')).toBe('0')
    expect(card.text()).toContain('Bash')
    expect(card.text()).toContain('第一步')
  })

  it('opens the approval on click', async () => {
    const wrapper = await mountPage()
    await wrapper.get('.m-notify').trigger('click')
    expect(mocks.push).toHaveBeenCalledWith({
      path: '/approvals',
      query: { confirmation_id: 'c-1' },
    })
  })

  it('keeps Enter and Space keyboard activation', async () => {
    const wrapper = await mountPage()
    const card = wrapper.get('.m-notify')

    await card.trigger('keydown', { key: 'Enter' })
    expect(mocks.push).toHaveBeenCalledTimes(1)

    await card.trigger('keydown', { key: ' ' })
    expect(mocks.push).toHaveBeenCalledTimes(2)

    expect(mocks.push).toHaveBeenLastCalledWith({
      path: '/approvals',
      query: { confirmation_id: 'c-1' },
    })
  })

  it('shows the empty state when there is nothing to decide', async () => {
    mocks.getToolConfirmations.mockResolvedValue({ items: [], total: 0 })
    const wrapper = mount(MobileNotifications, { global: { stubs } })
    await flushPromises()
    expect(wrapper.find('.m-notify').exists()).toBe(false)
    expect(wrapper.find('.m-empty').exists()).toBe(true)
  })
})
