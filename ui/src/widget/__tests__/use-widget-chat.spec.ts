import { ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  chat: vi.fn(),
  stop: vi.fn(async () => {}),
  loadMessages: vi.fn(async () => {}),
  messages: [] as unknown[],
}))

vi.mock('@/shared/hooks/use-assistant-agent', () => ({
  useAssistantAgentChat: () => ({ loading: ref(false), handleAssistantAgentChat: mocks.chat }),
  useStopAssistantAgentChat: () => ({ handleStopAssistantAgentChat: mocks.stop }),
}))

vi.mock('@/shared/hooks/use-conversation', () => ({
  useGetConversationMessagesWithPage: () => ({
    loading: ref(false),
    messages: ref(mocks.messages),
    loadConversationMessagesWithPage: mocks.loadMessages,
  }),
}))

import { useWidgetChat } from '@/widget/use-widget-chat'

describe('useWidgetChat.send', () => {
  beforeEach(() => {
    mocks.messages = []
    mocks.chat.mockImplementation(async () => {})
    mocks.loadMessages.mockImplementation(async () => {})
  })

  it('新会话携带本机 device id 与图片', async () => {
    const chat = useWidgetChat()

    await chat.send('看看这张图', 'dev-local', ['https://cdn/a.png'])

    const args = mocks.chat.mock.calls[0]
    expect(args[0]).toBe('看看这张图')
    expect(args[1]).toEqual(['https://cdn/a.png'])
    expect(args[5]).toBe('dev-local')
    expect(args[6]).toBe(true)
  })

  it('纯图片消息（无文字）也能发送', async () => {
    const chat = useWidgetChat()

    await chat.send('', 'dev-local', ['https://cdn/a.png'])

    expect(mocks.chat).toHaveBeenCalledTimes(1)
    expect(mocks.chat.mock.calls[0][1]).toEqual(['https://cdn/a.png'])
  })

  it('已有会话缺省不传 device id（保持服务端绑定）', async () => {
    const chat = useWidgetChat()
    await chat.loadHistory('conv-1')

    await chat.send('继续上次的话题', 'dev-local')

    const args = mocks.chat.mock.calls[0]
    expect(args[2]).toBe('conv-1')
    expect(args[5]).toBeUndefined()
    expect(args[6]).toBe(false)
  })
})
