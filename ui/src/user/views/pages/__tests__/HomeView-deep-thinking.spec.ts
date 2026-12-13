import { flushPromises, shallowMount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, reactive } from 'vue'

import HomeView from '@/user/views/pages/HomeView.vue'

type MockRouteLike = {
  path: string
  fullPath: string
  query: Record<string, unknown>
  params: Record<string, unknown>
}

const mocks = vi.hoisted(() => ({
  route: undefined as MockRouteLike | undefined,
  routerReplace: vi.fn(),
  routerPush: vi.fn(),
  loadHomeIntent: vi.fn(),
  loadCurrentUser: vi.fn(),
  handleGenerateSuggestedQuestions: vi.fn(),
  handleGenerateAssistantAgentIntroduction: vi.fn(),
  handleAssistantAgentChat: vi.fn(),
  handleStopAssistantAgentChat: vi.fn(),
  handleDeleteAssistantAgentConversation: vi.fn(),
  loadAssistantAgentCapabilities: vi.fn(),
  loadAssistantAgentMessages: vi.fn(),
  loadAssistantAgentConversations: vi.fn(),
  handleAudioToText: vi.fn(),
  queryRef: undefined as { value: string } | undefined,
  messagesRef: undefined as { value: unknown[] } | undefined,
  conversationNameRef: undefined as { value: string } | undefined,
}))

vi.mock('vue-router', () => ({
  createRouter: vi.fn(() => ({
    beforeEach: vi.fn(),
    afterEach: vi.fn(),
  })),
  createWebHistory: vi.fn(),
  useRoute: () => mocks.route,
  useRouter: () => ({
    push: mocks.routerPush,
    replace: mocks.routerReplace,
  }),
}))

vi.mock('@/shared/stores/account', () => ({
  useAccountStore: () => ({
    account: { name: 'tester', avatar: '' },
    update: vi.fn(),
    clear: vi.fn(),
  }),
}))

vi.mock('@/shared/stores/credential', () => ({
  useCredentialStore: () => ({
    credential: { access_token: 'token', expire_at: 4102444800 },
  }),
}))

vi.mock('@/shared/utils/auth', () => ({
  isCredentialLoggedIn: () => true,
}))

vi.mock('@/shared/utils/storage', () => ({
  default: {
    get: vi.fn((_key: string, fallback: unknown) => fallback),
    set: vi.fn(),
    remove: vi.fn(),
    clear: vi.fn(),
  },
}))

vi.mock('@/user/hooks/use-home', async () => {
  const { ref } = await import('vue')
  return {
    useGetHomeIntent: () => ({
      loading: ref(false),
      loadHomeIntent: mocks.loadHomeIntent,
    }),
  }
})

vi.mock('@/shared/hooks/use-account', async () => {
  const { ref } = await import('vue')
  return {
    useGetCurrentUser: () => ({
      current_user: ref({ id: 'user-1', name: 'tester' }),
      loadCurrentUser: mocks.loadCurrentUser,
    }),
  }
})

vi.mock('@/shared/hooks/use-ai', async () => {
  const { ref } = await import('vue')
  return {
    useGenerateSuggestedQuestions: () => ({
      suggested_questions: ref([]),
      handleGenerateSuggestedQuestions: mocks.handleGenerateSuggestedQuestions,
    }),
  }
})

vi.mock('@/shared/hooks/use-chat-query-input', async () => {
  const { ref } = await import('vue')
  if (!mocks.queryRef) {
    mocks.queryRef = ref('')
  }
  return {
    useChatQueryInput: () => ({
      query: mocks.queryRef,
      queryTextareaRef: ref(null),
      adjustQueryTextareaHeight: vi.fn(),
      restoreQueryDraft: vi.fn(),
    }),
  }
})

vi.mock('@/shared/hooks/use-chat-image-upload', () => ({
  useChatImageUpload: () => ({
    triggerFileInput: vi.fn(),
    handleFileChange: vi.fn(),
  }),
}))

vi.mock('@/shared/hooks/use-assistant-agent', async () => {
  const { ref } = await import('vue')
  if (!mocks.messagesRef) {
    mocks.messagesRef = ref([])
  }
  return {
    useAssistantAgentChat: () => ({
      loading: ref(false),
      handleAssistantAgentChat: mocks.handleAssistantAgentChat,
    }),
    useGetAssistantAgentCapabilities: () => ({
      loading: ref(false),
      capabilities: ref({
        image_input: { enabled: false },
      }),
      loadAssistantAgentCapabilities: mocks.loadAssistantAgentCapabilities,
    }),
    useGenerateAssistantAgentIntroduction: () => ({
      loading: ref(false),
      handleGenerateAssistantAgentIntroduction: mocks.handleGenerateAssistantAgentIntroduction,
    }),
    useDeleteAssistantAgentConversation: () => ({
      loading: ref(false),
      handleDeleteAssistantAgentConversation: mocks.handleDeleteAssistantAgentConversation,
    }),
    useGetAssistantAgentMessagesWithPage: () => ({
      loading: ref(false),
      messages: mocks.messagesRef,
      loadAssistantAgentMessages: mocks.loadAssistantAgentMessages,
    }),
    useStopAssistantAgentChat: () => ({
      loading: ref(false),
      handleStopAssistantAgentChat: mocks.handleStopAssistantAgentChat,
    }),
    useGetAssistantAgentConversations: () => ({
      loading: ref(false),
      conversations: ref([]),
      loadAssistantAgentConversations: mocks.loadAssistantAgentConversations,
    }),
  }
})

vi.mock('@/shared/hooks/use-conversation', async () => {
  const { ref } = await import('vue')
  if (!mocks.conversationNameRef) {
    mocks.conversationNameRef = ref('')
  }
  return {
    useGetConversationName: () => ({
      loading: ref(false),
      name: mocks.conversationNameRef,
      loadConversationName: vi.fn(async (conversationId: string) => {
        if (conversationId === 'conversation-1') {
          mocks.conversationNameRef!.value = '历史会话 A'
        } else {
          mocks.conversationNameRef!.value = '历史会话 B'
        }
      }),
    }),
  }
})

vi.mock('@/shared/hooks/use-audio', async () => {
  const { ref } = await import('vue')
  return {
    useAudioToText: () => ({
      loading: ref(false),
      text: ref(''),
      handleAudioToText: mocks.handleAudioToText,
    }),
    useAudioPlayer: () => ({
      stopAudioStream: vi.fn(),
    }),
  }
})

vi.mock('@/shared/services/upload-file', () => ({
  uploadImage: vi.fn(),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: {
    error: vi.fn(),
    success: vi.fn(),
    warning: vi.fn(),
  },
}))

vi.mock('js-audio-recorder', () => ({
  default: vi.fn(),
}))

const componentStub = {
  template: '<div />',
}

const chatComposerStub = defineComponent({
  name: 'ChatComposer',
  props: {
    modelValue: { type: String, default: '' },
    showUploadButton: { type: Boolean, default: false },
    showImagePreviews: { type: Boolean, default: false },
    uploadDisabled: { type: Boolean, default: false },
  },
  emits: ['update:modelValue', 'submit'],
  template: `
    <div>
      <textarea
        :value="modelValue"
        @input="$emit('update:modelValue', $event.target.value)"
      />
      <button type="button" aria-label="发送消息" @click="$emit('submit')">发送消息</button>
    </div>
  `,
})

describe('HomeView deep thinking submit', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.route = reactive({
      path: '/home',
      fullPath: '/home',
      query: {} as Record<string, unknown>,
      params: {} as Record<string, unknown>,
    })
    mocks.loadHomeIntent.mockResolvedValue({
      intent: '继续探索你的需求',
      confidence: 0.8,
      should_ask_continue: false,
      resume_question: '',
      suggested_actions: [{ label: '继续聊', action: 'view_capabilities', icon: 'help' }],
      is_default: false,
    })
    mocks.loadCurrentUser.mockResolvedValue(undefined)
    mocks.loadAssistantAgentCapabilities.mockResolvedValue(undefined)
    mocks.loadAssistantAgentMessages.mockResolvedValue(undefined)
    mocks.loadAssistantAgentConversations.mockResolvedValue(undefined)
    mocks.handleGenerateAssistantAgentIntroduction.mockResolvedValue(undefined)
    mocks.handleAssistantAgentChat.mockResolvedValue(undefined)
    if (mocks.queryRef) {
      mocks.queryRef.value = ''
    }
    if (mocks.messagesRef) {
      mocks.messagesRef.value = []
    }
    if (mocks.conversationNameRef) {
      mocks.conversationNameRef.value = ''
    }
  })

  it('does not expose deep-thinking user toggle; chat requests are commander-decided', async () => {
    const wrapper = shallowMount(HomeView, {
      global: {
        stubs: {
          AiDynamicBackground: componentStub,
          AiMessage: componentStub,
          ChatComposer: chatComposerStub,
          HumanMessage: componentStub,
          ChatConversationSkeleton: componentStub,
          'a-button': componentStub,
          'icon-down': componentStub,
          'icon-poweroff': componentStub,
        },
      },
    })

    await flushPromises()

    const composer = wrapper.getComponent(chatComposerStub)
    expect(composer.props('showUploadButton')).toBe(true)
    expect(composer.props('showImagePreviews')).toBe(true)
    expect(composer.props('uploadDisabled')).toBe(false)

    await wrapper.find('textarea').setValue('帮我整理需求')
    await wrapper.find('button[aria-label="发送消息"]').trigger('click')
    await flushPromises()

    // 请求不携带任何用户深度思考开关：是否深度思考由入口指挥官自动决策；
    // 第 5 个参数是停止用的 AbortSignal，第 6 个是执行位置 override（未切换时 undefined），
    // 第 7 个是「本轮是否新建会话」（URL 无 conversation_id 时为 true，后端据此不复用旧会话），
    // 第 8 个是音频/视频/文档附件快照（本轮为空）。
    expect(mocks.handleAssistantAgentChat).toHaveBeenCalledWith(
      '帮我整理需求',
      [],
      '',
      expect.any(Function),
      expect.any(AbortSignal),
      undefined,
      true,
      { audio_urls: [], video_urls: [], file_urls: [] },
    )
  })

  it('renders the current conversation header when a conversation id is provided', async () => {
    mocks.route!.fullPath = '/home?conversation_id=conversation-1'
    mocks.route!.query = { conversation_id: 'conversation-1' }
    // 历史由 loadAssistantAgentMessages 拉取后填充；不能预置 messages，
    // 否则会命中「初始化期间已有消息则跳过重载」守卫（该守卫用于避免吞掉刚发出的消息）。
    mocks.messagesRef!.value = []
    mocks.loadAssistantAgentMessages.mockImplementation(async () => {
      mocks.messagesRef!.value = [
        {
          id: 'message-1',
          render_id: 'message-1',
          query: '你好',
          image_urls: [],
          agent_thoughts: [],
          answer: '你好',
          answer_parts: [],
          artifacts: [],
          suggested_questions: [],
          created_at: 1717526400,
        },
      ]
    })

    const wrapper = shallowMount(HomeView, {
      global: {
        stubs: {
          AiDynamicBackground: componentStub,
          AiMessage: componentStub,
          ChatComposer: chatComposerStub,
          HumanMessage: componentStub,
          ChatConversationSkeleton: componentStub,
          'a-button': componentStub,
          'icon-down': componentStub,
          'icon-poweroff': componentStub,
        },
      },
    })

    await flushPromises()

    expect(mocks.loadAssistantAgentMessages).toHaveBeenCalled()
    expect(mocks.conversationNameRef!.value).toBe('历史会话 A')
    expect(wrapper.text()).toContain('历史会话 A')
    expect(wrapper.text()).not.toContain('当前会话')
    expect(wrapper.text()).not.toContain('会话 ID')
  })
})
