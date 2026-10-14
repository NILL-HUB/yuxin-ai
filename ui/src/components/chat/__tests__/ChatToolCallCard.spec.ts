import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import ChatToolCallCard from '@/components/chat/ChatToolCallCard.vue'

// 2026-10-14：工具可声明「需要用户当场做个动作」（user_action），对话内渲染成可点击卡片。
// 背景：平台登录入口此前只在「本地设备」面板里，用户根本找不到；瞬时动作应当出现在
// 用户注意力所在处（这条消息上）。

const platformLogin = vi.fn()
const ButtonStub = {
  name: 'AButton',
  props: ['loading', 'type', 'size', 'disabled'],
  emits: ['click'],
  template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
}

const payload = (userAction?: Record<string, unknown>) => ({
  stage: 'tool',
  status: 'success',
  tool_label: '平台登录态',
  event_id: 'e1',
  user_action: userAction,
})

describe('ChatToolCallCard user_action', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    Object.defineProperty(window, 'yujianwoDesktop', {
      value: { platformLogin },
      configurable: true,
    })
  })

  it('renders an inline login card and triggers the desktop sign-in', async () => {
    platformLogin.mockResolvedValue({ ok: true })
    const wrapper = mount(ChatToolCallCard, {
      props: {
        payload: payload({ type: 'platform_login', platform: 'xhs', platform_name: '小红书' }),
      },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('需要先登录小红书')
    const button = wrapper.find('[data-test="chat-tool-call-action"] button')
    expect(button.exists()).toBe(true)
    await button.trigger('click')
    await flushPromises()

    expect(platformLogin).toHaveBeenCalledWith('xhs')
    expect(wrapper.text()).toContain('小红书 已登录')
  })

  it('shows a readable note when the user closes the sign-in window', async () => {
    platformLogin.mockResolvedValue({ ok: false, reason: 'window_closed' })
    const wrapper = mount(ChatToolCallCard, {
      props: { payload: payload({ type: 'platform_login', platform: 'xhs', platform_name: '小红书' }) },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()
    await wrapper.find('[data-test="chat-tool-call-action"] button').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('已取消登录')
  })

  it('explains that sign-in needs the desktop app when no bridge exists', async () => {
    Object.defineProperty(window, 'yujianwoDesktop', { value: undefined, configurable: true })
    const wrapper = mount(ChatToolCallCard, {
      props: { payload: payload({ type: 'platform_login', platform: 'xhs', platform_name: '小红书' }) },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('需要在桌面客户端里完成')
  })

  it('renders no action area for ordinary tool calls', async () => {
    const wrapper = mount(ChatToolCallCard, {
      props: { payload: payload() },
      global: { stubs: { 'a-button': ButtonStub } },
    })
    await flushPromises()

    expect(wrapper.find('[data-test="chat-tool-call-action"]').exists()).toBe(false)
  })
})
