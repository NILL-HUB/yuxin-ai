import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useAssistantAgentChat } from '@/shared/hooks/use-assistant-agent'
import * as assistantAgentService from '@/shared/services/assistant-agent'

const state = vi.hoisted(() => ({
  query: {} as Record<string, unknown>,
  desktopDeviceId: '',
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: state.query }),
}))

vi.mock('@/shared/config', () => ({
  getDesktopDeviceId: () => state.desktopDeviceId,
}))

vi.mock('@/shared/services/assistant-agent', () => ({
  assistantAgentChat: vi.fn(),
  assistantAgentGenerateIntroduction: vi.fn(),
  deleteAssistantAgentConversation: vi.fn(),
  getAssistantAgentCapabilities: vi.fn(),
  getAssistantAgentConversations: vi.fn(),
  getAssistantAgentMessagesWithPage: vi.fn(),
  stopAssistantAgentChat: vi.fn(),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: { success: vi.fn() },
}))

const chatMock = vi.mocked(assistantAgentService.assistantAgentChat)

const callChat = async (
  conversationId: string,
  override?: string,
) => {
  const { handleAssistantAgentChat } = useAssistantAgentChat()
  await handleAssistantAgentChat(
    'q',
    [],
    conversationId,
    vi.fn(),
    undefined,
    override,
  )
  return chatMock.mock.calls.at(-1)
}

describe('useAssistantAgentChat execution target', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    state.query = {}
    state.desktopDeviceId = ''
    chatMock.mockResolvedValue(undefined as never)
  })

  it('web new conversation defaults to no device (cloud)', async () => {
    const call = await callChat('')

    expect(call?.[4]).toBeUndefined()
  })

  it('desktop new conversation defaults to local device', async () => {
    state.desktopDeviceId = 'desktop-device'

    const call = await callChat('')

    expect(call?.[4]).toBe('desktop-device')
  })

  it('existing conversation preserves server binding on desktop', async () => {
    state.desktopDeviceId = 'desktop-device'

    const call = await callChat('conversation-1')

    expect(call?.[4]).toBeUndefined()
  })

  it('route selection and explicit cloud override win over desktop default', async () => {
    state.desktopDeviceId = 'desktop-device'
    state.query = { device_id: 'route-device' }

    expect((await callChat(''))?.[4]).toBe('route-device')
    expect((await callChat('', ''))?.[4]).toBe('')
    expect((await callChat('', 'explicit-device'))?.[4]).toBe('explicit-device')
  })
})
