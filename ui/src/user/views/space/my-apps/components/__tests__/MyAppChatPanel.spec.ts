import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  chatWithMyApp: vi.fn(),
  stopMyAppChat: vi.fn(),
  generateSuggestedQuestions: vi.fn(),
  messageError: vi.fn(),
}))

vi.mock('@/shared/services/my-apps', () => ({
  chatWithMyApp: mocks.chatWithMyApp,
  stopMyAppChat: mocks.stopMyAppChat,
}))

vi.mock('@/shared/services/ai', () => ({
  generateSuggestedQuestions: mocks.generateSuggestedQuestions,
}))

vi.mock('@/shared/services/upload-file', () => ({
  uploadImage: vi.fn(),
}))

vi.mock('@/shared/hooks/use-chat-image-upload', () => ({
  useChatImageUpload: () => ({
    triggerFileInput: vi.fn(),
    handleFileChange: vi.fn(),
  }),
}))

vi.mock('@/shared/hooks/use-audio', () => ({
  useAudioToText: () => ({
    loading: { value: false },
    text: { value: '' },
    handleAudioToText: vi.fn(),
  }),
  waitForRef: async () => {},
}))

// js-audio-recorder 在 jsdom 下会触碰浏览器音频 API，直接替身
vi.mock('js-audio-recorder', () => ({
  default: class {
    start() {}
    stop() {}
    getWAVBlob() {
      return new Blob()
    }
  },
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: {
    error: mocks.messageError,
    success: vi.fn(),
  },
}))

vi.mock('@/shared/stores/account', () => ({
  useAccountStore: () => ({ account: { id: 'acc-1', name: '小钰', email: '', avatar: '' } }),
}))

import MyAppChatPanel from '@/user/views/space/my-apps/components/MyAppChatPanel.vue'

const slotStub = { template: '<div><slot /></div>' }

const timelineStub = {
  props: ['messages', 'account', 'app', 'loading', 'textToSpeechEnable'],
  emits: ['selectSuggestedQuestion'],
  template:
    '<div data-testid="timeline"><span data-testid="timeline-count">{{ messages.length }}</span><button data-testid="suggest" @click="$emit(\'selectSuggestedQuestion\', \'帮我再写一段\')">suggest</button></div>',
}

const composerStub = {
  props: ['modelValue', 'placeholder', 'submitLoading', 'streaming'],
  emits: ['update:modelValue', 'submit', 'stop', 'clear', 'keydown', 'input'],
  template:
    '<div data-testid="composer" :data-streaming="String(streaming)"><textarea :value="modelValue" @input="$emit(\'update:modelValue\', $event.target.value)" /><button data-testid="send" @click="$emit(\'submit\')">send</button><button data-testid="stop" @click="$emit(\'stop\')">stop</button></div>',
}

const globalStubs = {
  'chat-message-timeline': timelineStub,
  'chat-composer': composerStub,
  'a-avatar': slotStub,
  ToolConfirmationCard: slotStub,
}

const mountPanel = async () => {
  const wrapper = mount(MyAppChatPanel, {
    props: { app: { id: 'app-1', name: '智能写作助手', icon: '' }, sourceLabel: '管理员分配' },
    global: { stubs: globalStubs },
  })
  await flushPromises()
  return wrapper
}

describe('MyAppChatPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('shows the empty state before any message', async () => {
    const wrapper = await mountPanel()
    expect(wrapper.text()).toContain('发送一条消息开始对话')
    expect(wrapper.text()).toContain('智能写作助手')
  })

  it('sends through the my-app chat API and renders the streamed answer', async () => {
    mocks.chatWithMyApp.mockImplementation(
      async (_appId: string, _req: unknown, onData: (e: unknown) => void) => {
        onData({ event: 'agent_message', data: { id: 'm1', answer: '你好呀', conversation_id: 'c1' } })
        onData({ event: 'agent_end', data: { id: 'm1', task_id: 't1' } })
      },
    )

    const wrapper = await mountPanel()
    await wrapper.find('textarea').setValue('帮我写一段文案')
    await wrapper.find('[data-testid="send"]').trigger('click')
    await flushPromises()

    expect(mocks.chatWithMyApp).toHaveBeenCalledWith(
      'app-1',
      expect.objectContaining({ query: '帮我写一段文案' }),
      expect.any(Function),
    )
  })

  it('stops the running round through the my-app stop API', async () => {
    mocks.chatWithMyApp.mockImplementation(
      async (_appId: string, _req: unknown, onData: (e: unknown) => void) => {
        // 真实事件首个 payload 携带 message_id/task_id（面板据此记录本轮 task_id）
        onData({
          event: 'agent_message',
          data: {
            id: 'm1',
            message_id: 'm1',
            task_id: 't1',
            conversation_id: 'c1',
            answer: '写好了',
          },
        })
        // 模拟流仍未结束（长回答持续推送）
        await new Promise(() => {})
      },
    )
    mocks.stopMyAppChat.mockResolvedValue({ data: {} })

    const wrapper = await mountPanel()
    await wrapper.find('textarea').setValue('帮我写文案')
    await wrapper.find('[data-testid="send"]').trigger('click')
    await flushPromises()

    // 流式中 composer 进入停止态（ZCode 交互：发送按钮变停止）
    expect(wrapper.find('[data-testid="composer"]').attributes('data-streaming')).toBe('true')

    await wrapper.find('[data-testid="stop"]').trigger('click')
    await flushPromises()

    expect(mocks.stopMyAppChat).toHaveBeenCalledWith('app-1', 't1')
  })

  it('submits a suggested question when clicked', async () => {
    mocks.chatWithMyApp.mockImplementation(async () => {})
    mocks.generateSuggestedQuestions.mockResolvedValue({ data: ['追问一'] })

    const wrapper = await mountPanel()
    await wrapper.find('textarea').setValue('第一问')
    await wrapper.find('[data-testid="send"]').trigger('click')
    await flushPromises()

    await wrapper.find('[data-testid="suggest"]').trigger('click')
    await flushPromises()

    expect(mocks.chatWithMyApp).toHaveBeenLastCalledWith(
      'app-1',
      expect.objectContaining({ query: '帮我再写一段' }),
      expect.any(Function),
    )
  })
})
