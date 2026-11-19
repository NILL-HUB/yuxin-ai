/**
 * 组件内对话（`/widget`）：与桌面/移动端同源的发送与流式处理。
 *
 * 只做组件需要的**单会话**能力（发送/流式/停止/切换会话），不接队列打断与
 * 断点续传（组件窗口从点击到回答都在前台，且不是长会话主入口）。
 * 复用：useAssistantAgentChat、useGetConversationMessagesWithPage、
 * applyChatStreamEvent、ChatComposer/AiMessage —— 不新建第二套对话链路。
 */
import { computed, nextTick, ref } from 'vue'
import { QueueEvent } from '@/shared/config'
import {
  useAssistantAgentChat,
  useStopAssistantAgentChat,
} from '@/shared/hooks/use-assistant-agent'
import { useGetConversationMessagesWithPage } from '@/shared/hooks/use-conversation'
import { createChatRenderId, applyChatStreamEvent } from '@/shared/views/chat-stream'
import type { StreamState } from '@/shared/views/chat-stream'

type WidgetMessage = {
  id: string
  conversation_id?: string
  query?: string
  image_urls?: string[]
  invoke_from?: string
  answer?: string
  answer_parts?: Record<string, unknown>[]
  artifacts?: Record<string, unknown>[]
  agent_thoughts?: Record<string, unknown>[]
  latency?: number
  total_token_count?: number
  credits?: number
  loading?: boolean
  render_id?: string
  created_at?: number | string
}

export const useWidgetChat = () => {
  const { loading: chatLoading, handleAssistantAgentChat } = useAssistantAgentChat()
  const { handleStopAssistantAgentChat } = useStopAssistantAgentChat()
  const {
    loading: historyLoading,
    messages: historyMessages,
    loadConversationMessagesWithPage,
  } = useGetConversationMessagesWithPage()

  const conversationId = ref('')
  /** 流式占位（在历史消息之前，前端统一按"新在前"存放，展示时反转）。 */
  const streamingMessage = ref<WidgetMessage | null>(null)
  const streaming = ref(false)
  const error = ref('')

  let abortController: AbortController | null = null
  let taskId = ''

  /** 展示顺序：旧 → 新。 */
  const displayMessages = computed<WidgetMessage[]>(() => {
    const history = (historyMessages.value as unknown as WidgetMessage[]).slice().reverse()
    return streamingMessage.value ? [...history, streamingMessage.value] : history
  })

  const loadHistory = async (id: string) => {
    conversationId.value = id
    streamingMessage.value = null
    error.value = ''
    if (!id) {
      historyMessages.value = []
      return
    }
    try {
      await loadConversationMessagesWithPage(id, true)
    } catch {
      error.value = 'historyFailed'
    }
  }

  const reset = () => {
    conversationId.value = ''
    historyMessages.value = []
    streamingMessage.value = null
    streaming.value = false
    error.value = ''
  }

  const send = async (text: string, deviceId?: string, imageUrls: string[] = []) => {
    const query = text.trim()
    if ((!query && !imageUrls.length) || streaming.value) return
    const isNewConversation = !conversationId.value
    error.value = ''
    streaming.value = true
    taskId = ''

    const item: WidgetMessage = {
      id: '',
      conversation_id: conversationId.value,
      query,
      image_urls: [...imageUrls],
      answer: '',
      answer_parts: [],
      artifacts: [],
      agent_thoughts: [],
      latency: 0,
      total_token_count: 0,
      loading: true,
      render_id: createChatRenderId('widget'),
    }
    streamingMessage.value = item

    let state: StreamState = {
      position: 0,
      message_id: '',
      task_id: '',
      conversation_id: conversationId.value,
      billingEvents: [],
    }
    const controller = new AbortController()
    abortController = controller

    try {
      await handleAssistantAgentChat(
        query,
        imageUrls,
        conversationId.value,
        (event) => {
          const result = applyChatStreamEvent(item as never, event as never, state)
          state = result.state
          if (state.message_id && !item.id) item.id = state.message_id
          if (state.task_id && !taskId) taskId = state.task_id
          if (state.conversation_id && state.conversation_id !== conversationId.value) {
            // 首轮由服务端建会话：记住 id，下一句直接续同一会话
            conversationId.value = state.conversation_id
            item.conversation_id = state.conversation_id
          }
          if (String((event as { event?: string }).event || '') === QueueEvent.agentEnd) {
            item.loading = false
          }
        },
        controller.signal,
        // 只有新会话携带本机默认；已有会话不传（缺省=保持服务端绑定），
        // 避免续聊云端会话时被静默改绑到设备。
        isNewConversation ? deviceId : undefined,
        isNewConversation,
      )
    } catch (err) {
      item.loading = false
      error.value = 'failed'
      throw err
    } finally {
      streaming.value = false
      abortController = null
    }
  }

  const stop = async () => {
    abortController?.abort()
    abortController = null
    streaming.value = false
    if (streamingMessage.value) streamingMessage.value.loading = false
    if (taskId) {
      try {
        await handleStopAssistantAgentChat(taskId)
      } catch {
        /* 停止失败不阻断 UI */
      }
    }
  }

  return {
    conversationId,
    chatLoading,
    historyLoading,
    displayMessages,
    streaming,
    error,
    loadHistory,
    reset,
    send,
    stop,
  }
}

/** 滚动容器贴底（组件对话/会话切换后调用）。 */
export const scrollToBottom = async (el: HTMLElement | null) => {
  await nextTick()
  if (el) el.scrollTop = el.scrollHeight
}
