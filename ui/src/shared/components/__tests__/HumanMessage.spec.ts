import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

import HumanMessage from '../HumanMessage.vue'

vi.mock('@/shared/utils/clipboard', () => ({
  copyTextToClipboard: vi.fn(),
}))

vi.mock('@/shared/utils/helper', () => ({
  getUserAvatarUrl: () => '',
}))

describe('HumanMessage.vue', () => {
  const mountHumanMessage = (props: Record<string, unknown> = {}) =>
    mount(HumanMessage, {
      props: {
        account: {
          name: '用户',
          avatar: '',
        },
        query: '这是一段非常长的用户消息内容 '.repeat(20),
        image_urls: [],
        ...props,
      },
      global: {
        stubs: {
          'a-avatar': {
            props: ['imageUrl', 'size', 'shape'],
            template: '<div class="avatar-stub" :data-image-url="imageUrl"><slot /></div>',
          },
          'a-image': {
            props: ['src'],
            template: '<img class="image-stub" :src="src" />',
          },
          'icon-copy': true,
        },
      },
    })

  it('renders a token-based bubble constrained by the chat column width', () => {
    const wrapper = mountHumanMessage()

    const bubble = wrapper.get('.chat-user-message__bubble')

    expect(wrapper.get('.justify-end').classes()).toEqual(
      expect.arrayContaining(['max-w-full', 'min-w-0']),
    )
    expect(bubble.classes()).toContain('chat-user-message__bubble')
    // 历史缺陷：气泡曾硬编码粉色玻璃拟态（rgba/渐变/blur），违反主题 token 规范
    expect(wrapper.find('.glass-message-bubble').exists()).toBe(false)
  })

  it('preserves user line breaks and indentation without parsing markdown', () => {
    const query = '第一行\n  缩进的第二行\n\n**不是加粗**\n# 不是标题'
    const wrapper = mountHumanMessage({ query })

    const block = wrapper.get('.chat-user-message__bubble .plain-text-block')
    expect(block.text()).toContain('第一行\n  缩进的第二行\n\n**不是加粗**\n# 不是标题')
    // 用户输入禁止按 Markdown 解析：不应出现 strong / h1
    expect(wrapper.find('.markdown-body').exists()).toBe(false)
    expect(wrapper.find('strong').exists()).toBe(false)
    expect(wrapper.find('h1').exists()).toBe(false)
  })
})
