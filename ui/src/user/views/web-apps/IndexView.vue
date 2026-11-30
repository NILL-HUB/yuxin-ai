<script setup lang="ts">
import AiMessage from '@/shared/components/AiMessage.vue'
import ChatComposer from '@/shared/components/ChatComposer.vue'
import ChatSubmitChoiceModal from '@/shared/components/ChatSubmitChoiceModal.vue'
import ToolConfirmationCard from '@/shared/components/ToolConfirmationCard.vue'
import HumanMessage from '@/shared/components/HumanMessage.vue'
import ChatConversationSkeleton from '@/shared/components/skeletons/ChatConversationSkeleton.vue'
import UserRecycleBinDeleteModal from '@/user/components/recycle-bin/UserRecycleBinDeleteModal.vue'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import { useGenerateSuggestedQuestions } from '@/shared/hooks/use-ai'
import { useChatImageUpload } from '@/shared/hooks/use-chat-image-upload'
import { useAudioPlayer, useAudioToText, waitForRef } from '@/shared/hooks/use-audio'
import { useChatQueryInput } from '@/shared/hooks/use-chat-query-input'
import { useChatQueue } from '@/shared/hooks/use-chat-queue'
import { subscribeRealtimeSignal } from '@/shared/services/realtime-signal'
import { useExternalRunStream } from '@/shared/hooks/use-external-run-stream'
import { waitForIdleOrTimeout } from '@/shared/utils/wait-for-idle'
import { connectRunStream, isSyntheticFrame } from '@/shared/utils/run-stream'
import { probeConversationActiveRun } from '@/shared/utils/active-run'
import type { ChatQueueItem } from '@/shared/services/chat-queue'
import {
  useDeleteConversation,
  useGetConversationMessagesWithPage,
  useUpdateConversationIsPinned,
} from '@/shared/hooks/use-conversation'
import {
  useGetAppConversations,
  useGetWebApp,
  useStopWebAppChat,
  useWebAppChat,
} from '@/user/hooks/use-web-app'
import { uploadImage } from '@/shared/services/upload-file'
import {
  confirmToolConfirmation,
  postToolConfirmationCancel,
  postToolConfirmationRedirect,
} from '@/shared/services/tool-confirmation'
import { useAccountStore } from '@/shared/stores/account'
import { Message } from '@arco-design/web-vue'
import AudioRecorder from 'js-audio-recorder'
import type { GetWebAppConversationsResponse } from '@/shared/models/web-app'
import { getChatRunStatus, stopChatRun } from '@/shared/services/assistant-agent'
import {
  applyChatStreamEvent,
  withChatRenderId,
  type ToolConfirmationPrompt,
  type StreamMessage,
  type StreamState,
} from '@/shared/views/chat-stream'
import {
  CHAT_MESSAGE_MIN_ITEM_SIZE,
  buildChatMessageSizeDependencies,
} from '@/shared/views/chat-message-size'
import { normalizeMessageMetrics, type MessageMetrics } from '@/shared/views/chat-metrics'
import { cloneDeep } from 'lodash'
import { useI18n } from 'vue-i18n'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { DynamicScroller, DynamicScrollerItem } from 'vue-virtual-scroller'
import 'vue-virtual-scroller/dist/vue-virtual-scroller.css'
import UpdateNameModal from './components/UpdateNameModal.vue'

// 1.定义页面所需数据
const route = useRoute()
const { t } = useI18n()
const updateConversationNameModalVisible = ref(false)
const updateConversationNameId = ref('')
type ConversationSummary = GetWebAppConversationsResponse['data'][number]
type RecorderLike = {
  start: () => Promise<unknown>
  stop: () => Promise<unknown> | void
  getWAVBlob: () => Blob
}
type ScrollerLike = {
  $el?: HTMLElement
  scrollToBottom?: () => void
}
const newConversation = ref<ConversationSummary | null>(null)
const selectedConversation = ref('')
const image_urls = ref<string[]>([])
const WEB_APP_QUERY_DRAFT_STORAGE_KEY_PREFIX = 'draft:web-apps:query'
const fileInput = ref<HTMLInputElement | null>(null)
const setQueryTextareaRef = (element: HTMLTextAreaElement | null) => {
  queryTextareaRef.value = element
}
const setFileInputRef = (element: HTMLInputElement | null) => {
  fileInput.value = element
}
const uploadFileLoading = ref(false)
const { triggerFileInput, handleFileChange } = useChatImageUpload({
  imageUrls: image_urls,
  uploadFileLoading,
  fileInput,
  uploadImage,
  onError: (message) => Message.error(message),
  onSuccess: (message) => Message.success(message),
})
const isRecording = ref(false) // 是否正在录音
const audioBlob = ref<Blob | null>(null) // 录音后音频的blob
let recorder: RecorderLike | null = null // RecordRTC实例
const message_id = ref('')
const task_id = ref('')
const toolConfirmationPrompt = ref<ToolConfirmationPrompt | null>(null)
const scroller = ref<ScrollerLike | null>(null)
const scrollHeight = ref(0)
const accountStore = useAccountStore()
const { loading: getWebAppLoading, web_app, loadWebApp } = useGetWebApp()
const {
  loading: getWebAppConversationsLoading,
  pinned_conversations,
  unpinned_conversations,
  loadWebAppConversations,
} = useGetAppConversations()
const {
  deleteTarget: conversationDeleteTarget,
  deleteLoading: conversationDeleteLoading,
  handleDeleteConversation,
  confirmDeleteConversation,
} = useDeleteConversation()
const {
  loading: getConversationMessagesWithPageLoading,
  messages,
  loadConversationMessagesWithPage,
} = useGetConversationMessagesWithPage()
const { handleUpdateConversationIsPinned } = useUpdateConversationIsPinned()
const { loading: webAppChatLoading, handleWebAppChat } = useWebAppChat()
const { handleStopWebAppChat } = useStopWebAppChat()

// 对话排队：与助手共用服务端队列（web_app 会话由当前账号创建）。
const chatQueue = useChatQueue({
  scope: 'web-app',
  enableClientDispatch: false,
  pollIntervalMs: 2000,
  getConversationId: () => {
    const id = String(selectedConversation.value || '')
    return id === 'new_conversation' ? '' : id
  },
  isRunning: () => webAppChatLoading.value,
  sendQueued: (item) => sendQueuedMessage(item),
  onError: (message) => Message.warning(message),
})
let offRealtimeSignal: (() => void) | null = null
const {
  items: chatQueueItems,
  paused: chatQueuePaused,
  claiming: chatQueueClaiming,
  choiceVisible: chatQueueChoiceVisible,
  activeRunId: chatQueueActiveRunId,
  activeMessageId: chatQueueActiveMessageId,
} = chatQueue
let userStopped = false
const activeRunId = ref('')
const { suggested_questions, handleGenerateSuggestedQuestions } = useGenerateSuggestedQuestions()
const can_image_input = computed(() => {
  if (web_app.value) {
    if (web_app.value?.app_config?.capabilities?.image_input?.enabled === true) {
      return true
    }
    return web_app.value?.app_config?.features?.includes('image_input')
  }
  return false
})
const can_speech_to_text = computed(() => {
  if (web_app.value) {
    return web_app.value?.app_config?.speech_to_text?.enable
  }
  return false
})
const openingQuestions = computed(() => {
  return (web_app.value?.app_config?.opening_questions || []).filter(
    (item: string) => item.trim() !== '',
  )
})
const { loading: audioToTextLoading, text, handleAudioToText } = useAudioToText()
const { startAudioStream, stopAudioStream } = useAudioPlayer()

const getWebAppQueryDraftStorageKey = () => {
  return `${WEB_APP_QUERY_DRAFT_STORAGE_KEY_PREFIX}:${String(route.params?.token ?? '')}`
}

const {
  query,
  queryTextareaRef,
  adjustQueryTextareaHeight,
  restoreQueryDraft: restoreWebAppQueryDraft,
} = useChatQueryInput({
  getDraftKey: getWebAppQueryDraftStorageKey,
  minHeight: 36,
  maxHeight: 220,
})

const isInputBreathing = computed(() => {
  return isRecording.value || audioToTextLoading.value
})

const handleQueryKeydown = (event: KeyboardEvent) => {
  const isSubmitShortcut =
    event.key === 'Enter' &&
    !event.shiftKey &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.altKey &&
    !event.isComposing

  if (!isSubmitShortcut) return
  event.preventDefault()
  handleSubmit()
}

// 2.定义会话计算属性，动态展示当前选中会话
const conversation = computed(() => {
  // 2.1 判断是否选中新会话，如果是则直接返回新会话数据
  if (selectedConversation.value === 'new_conversation') {
    return newConversation.value
  } else if (selectedConversation.value !== '') {
    // 2.2 查询置顶会话数据，如果不为空则直接返回
    const item = pinned_conversations.value.find((item) => item.id === selectedConversation.value)
    if (item) return item

    // 2.3 置顶会话查询不到数据，则查询非置顶数据
    return unpinned_conversations.value.find((item) => item.id === selectedConversation.value)
  }
  return null
})

// 3.定义保存滚动高度函数
const saveScrollHeight = () => {
  const scrollerElement = scroller.value?.$el
  if (!scrollerElement) return
  scrollHeight.value = scrollerElement.scrollHeight
}

// 4.定义修改指定状态处理器
const changeIsPinned = async (idx: number, origin_is_pinned: boolean) => {
  // 3.1 根据idx提取数据
  const conversation = origin_is_pinned
    ? pinned_conversations.value[idx]
    : unpinned_conversations.value[idx]

  // 3.2 调用hooks发起api请求
  await handleUpdateConversationIsPinned(conversation.id, !origin_is_pinned, () => {
    // 3.3 执行成功调用回调，更新会话位置
    if (origin_is_pinned) {
      pinned_conversations.value.splice(idx, 1)
      unpinned_conversations.value.push(conversation)
    } else {
      unpinned_conversations.value.splice(idx, 1)
      pinned_conversations.value.push(conversation)
    }
  })
}

// 5.定义修改会话名字处理器
const updateName = (idx: number, origin_is_pinned: boolean) => {
  // 4.1 根据idx提取数据
  const conversation = origin_is_pinned
    ? pinned_conversations.value[idx]
    : unpinned_conversations.value[idx]

  // 4.2 更新响应数据状态
  updateConversationNameId.value = conversation.id
  updateConversationNameModalVisible.value = true
}

// 6.定义更新会话名字成功处理器
const successUpdateNameCallback = (conversation_id: string, conversation_name: string) => {
  // 5.1 先查询置顶会话对应的记录索引
  let idx = pinned_conversations.value.findIndex((item) => item.id === conversation_id)

  // 5.2 判断索引值是否为-1
  if (idx !== -1) {
    // 5.2 置顶会话
    pinned_conversations.value[idx]['name'] = conversation_name
  } else {
    idx = unpinned_conversations.value.findIndex((item) => item.id === conversation_id)
    if (idx !== -1) unpinned_conversations.value[idx]['name'] = conversation_name
  }
}

// 7.定义删除回话处理器
const deleteConversation = async (idx: number, origin_is_pinned: boolean) => {
  // 6.1 根据idx提取数据
  const conversation = origin_is_pinned
    ? pinned_conversations.value[idx]
    : unpinned_conversations.value[idx]

  // 6.2 调用hooks发起请求
  handleDeleteConversation(
    conversation.id,
    () => {
      // 6.3 执行成功调用回调，删除回话
      if (origin_is_pinned) {
        pinned_conversations.value.splice(idx, 1)
      } else {
        unpinned_conversations.value.splice(idx, 1)
      }
    },
    conversation.name,
  )
}

// 8.定义新增会话处理器
const addConversation = () => {
  // 7.1 将选择会话切换到new_conversation
  selectedConversation.value = 'new_conversation'

  // 7.2 如果没有新会话则创建一个
  if (!newConversation.value) {
    newConversation.value = {
      id: '',
      name: 'New Conversation',
      summary: '',
      created_at: 0,
    }
  }
}

// 9.定义还原滚动高度函数
const restoreScrollPosition = () => {
  const scrollerElement = scroller.value?.$el
  if (!scrollerElement) return
  scrollerElement.scrollTop = scrollerElement.scrollHeight - scrollHeight.value
}

const handleScroll = async (event: UIEvent) => {
  const { scrollTop } = event.target as HTMLElement
  if (scrollTop <= 0 && !webAppChatLoading.value) {
    const currentConversation = conversation.value
    if (!currentConversation?.id) return
    saveScrollHeight()
    await loadConversationMessagesWithPage(currentConversation.id, false)
    await nextTick()
    restoreScrollPosition()
  }
}

// 11.定义输入框提交函数
const handleSubmit = async () => {
  userStopped = false
  activeRunId.value = ''
  // 11.1 检测是否录入了query，如果没有则结束
  if (query.value.trim() === '') {
    Message.warning('用户提问不能为空')
    return
  }

  // 11.2 检测上次提问是否结束，如果没结束不能发起新提问
  if (webAppChatLoading.value) {
    // 工具确认等待期允许执行中纠正：把新消息作为 redirect 注入当前轮。
    const pendingConfirmation = toolConfirmationPrompt.value
    if (pendingConfirmation && pendingConfirmation.status !== 'confirmed' && pendingConfirmation.status !== 'cancelled') {
      try {
        await postToolConfirmationRedirect(pendingConfirmation.id, query.value.trim())
        pendingConfirmation.status = 'cancelled'
        pendingConfirmation.execution_summary = '已收到纠正，正在重新规划...'
        query.value = ''
        Message.success('已收到纠正，Agent 将按新指令继续')
      } catch {
        Message.error('发送纠正失败，请重试')
      }
      return
    }
    // 非工具确认期：运行中提交弹「立即发送（打断）/ 排队等待」。
    chatQueue.openChoice({ query: query.value.trim(), imageUrls: [...image_urls.value] })
    return
  }
  if (image_urls.value.length > 0 && !can_image_input.value) {
    Message.warning('当前 WebApp 不支持图片输入，请移除图片后重试')
    return
  }

  // 11.3 满足条件，处理正式提问的前置工作，涵盖：清空建议问题、删除消息id、任务id
  suggested_questions.value = []
  message_id.value = ''
  task_id.value = ''
  stopAudioStream()
  const selectedConversationTmp = cloneDeep(selectedConversation.value)

  // 11.4 往消息列表中添加基础人类消息
  messages.value.unshift(withChatRenderId({
    id: '',
    conversation_id: '',
    query: query.value,
    image_urls: image_urls.value,
    input_parts: [],
    answer: '',
    answer_parts: [],
    artifacts: [],
    total_token_count: 0,
    latency: 0,
    agent_thoughts: [],
    suggested_questions: [],
    created_at: 0,
  }, 'web-app'))

  // 11.5 初始化推理过程数据，并清空输入数据
  let streamState: StreamState = {
    position: 0,
    message_id: message_id.value,
    task_id: task_id.value,
    conversation_id:
      selectedConversation.value === 'new_conversation' ? '' : selectedConversation.value,
    billingEvents: [],
  }
  const requestStartAt = Date.now()
  const humanQuery = query.value
  const humanImageUrls = image_urls.value
  query.value = ''
  image_urls.value = []

  // 11.6 调用hooks发起请求
  const req = {
    conversation_id:
      selectedConversation.value === 'new_conversation' ? '' : selectedConversation.value,
    query: humanQuery,
    image_urls: humanImageUrls,
  }
  let chatSucceeded = false
  // 已消费的原始帧数：SSE 断开后用 after=该值断点续传（合成引导帧不计）
  let consumedFrames = 0
  const handleStreamEvent = (event_response: Record<string, unknown>) => {
      if (!isSyntheticFrame(event_response)) consumedFrames += 1
      const eventData = event_response as { data?: { run_id?: string } }
      if (eventData?.data?.run_id) {
        activeRunId.value = String(eventData.data.run_id)
      }
      const currentMessage = messages.value[0] as StreamMessage | undefined
      if (!currentMessage) return

      const streamResult = applyChatStreamEvent(currentMessage, event_response, streamState)
      streamState = streamResult.state

      if (message_id.value === '' && streamResult.state.message_id) {
        task_id.value = streamResult.state.task_id
        message_id.value = streamResult.state.message_id
      }

      if (streamResult.didUpdate) {
        if (streamResult.state.toolConfirmationPrompt) {
          toolConfirmationPrompt.value = streamResult.state.toolConfirmationPrompt
        }
        scroller.value?.scrollToBottom?.()
      }
  }

  try {
    await handleWebAppChat(String(route.params?.token), req, handleStreamEvent)
    chatSucceeded = true
  } catch {
    let resumedFinished = false
    if (activeRunId.value && !userStopped) {
      // run 已创建：按游标断点续传（复用 GET /runs/<id>/stream）
      const resumed = await connectRunStream({
        runId: activeRunId.value,
        after: consumedFrames,
        onEvent: handleStreamEvent,
        onCursor: (cursor) => {
          consumedFrames = cursor
        },
      })
      if (resumed.reason === 'finished') {
        resumedFinished = true
        chatSucceeded = true
      } else if (resumed.reason === 'exhausted' || resumed.reason === 'gone') {
        Message.warning(t('chat.streamInterrupted'))
      }
    }
    if (resumedFinished) {
      // 续传成功：跳过输入回滚，继续后续收尾
    } else {
    const firstMessage = messages.value[0]
    let shouldRestoreInput = false
    if (
      firstMessage &&
      firstMessage.id === '' &&
      firstMessage.answer === '' &&
      firstMessage.query === humanQuery
    ) {
      messages.value.shift()
      shouldRestoreInput = true
    }
    if (shouldRestoreInput) {
      query.value = humanQuery
      image_urls.value = humanImageUrls
      await nextTick(() => adjustQueryTextareaHeight())
    }
    }
  }

  if (!chatSucceeded) return

  normalizeMessageMetrics(
    messages.value[0] as MessageMetrics,
    Math.max(Date.now() - requestStartAt, 0),
  )

  // 11.13 消息正常判断结束的情况下，判断是否是新会话
  if (messages.value.length > 0) {
    if (selectedConversationTmp === 'new_conversation') {
      // 11.14 将newConversation填充到会话列表中
      unpinned_conversations.value.unshift({
        id: messages.value[0].conversation_id,
        name: 'New Conversation',
        summary: '',
        created_at: messages.value[0].created_at,
      })
      // 11.15 清空newConversation并修改选中
      newConversation.value = null
      if (selectedConversation.value === 'new_conversation') {
        selectedConversation.value = messages.value[0].conversation_id
      }
    }
    // 11.16 判断是否开启建议问题生成，如果开启了则发起api请求获取数据
    if (web_app.value?.app_config?.suggested_after_answer.enable && message_id.value) {
      handleGenerateSuggestedQuestions(message_id.value)
      setTimeout(() => scroller.value?.scrollToBottom?.(), 100)
    }

    // 11.17 判断是否自动播放
    if (
      web_app.value?.app_config?.text_to_speech.enable &&
      web_app.value?.app_config?.text_to_speech.auto_play &&
      message_id.value
    ) {
      startAudioStream(message_id.value)
    }
  }

  // 队列驱动：本轮结束自动发送下一条；用户停止不自动续跑。
  chatQueue.notifyRoundFinished({ stoppedByUser: userStopped })
}

// 12.定义切换会话处理器
const changeConversation = async (conversation_id: string) => {
  stopAudioStream()

  // 12.1 先暂停并清空会话
  await handleStop()

  // 12.2 修改激活选项
  selectedConversation.value = conversation_id
}

// 13.定义停止会话函数
const handleStop = async (options: { pauseQueue?: boolean } = {}) => {
  const targetRunId = activeRunId.value || String(chatQueueActiveRunId.value || '')
  // 13.1 没有 run 且没有任务 id / 未在加载中：直接停止
  if (!targetRunId && (task_id.value === '' || !webAppChatLoading.value)) return
  const pauseQueue = options.pauseQueue !== false
  userStopped = true
  if (pauseQueue) void chatQueue.pause()

  // 13.2 优先按 run 取消（run 化后的统一停止语义）
  if (targetRunId) {
    try {
      await stopChatRun(targetRunId, { pauseQueue })
    } catch {
      // 任务可能刚好自然结束
    }
    return
  }
  await handleStopWebAppChat(String(route.params?.token), task_id.value)
}

/* ---------------- 对话排队（与助手同源） ---------------- */

const sendQueuedMessage = (item: ChatQueueItem): boolean => {
  if (webAppChatLoading.value) return false
  query.value = item.query
  image_urls.value = [...(item.image_urls || [])]
  void handleSubmit().catch(() => {})
  return true
}

const handleQueueChoice = async () => {
  const ok = await chatQueue.chooseQueue()
  if (!ok) return
  query.value = ''
  image_urls.value = []
  Message.success(t('chat.queue.enqueued'))
}

const handleQueueInterrupt = async () => {
  const pending = chatQueue.consumePending()
  if (!pending) return
  query.value = pending.query
  image_urls.value = [...(pending.imageUrls || [])]
  await handleStop()
  const idle = await waitForIdleOrTimeout(() => webAppChatLoading.value, 8000)
  if (!idle) webAppChatLoading.value = false
  await chatQueue.resume()
  await handleSubmit()
}

// 服务端派发的排队任务：逐字接管。
let externalRunConversationId = ''

const externalRunStream = useExternalRunStream({
  getConversationId: () => {
    const current = String(selectedConversation.value || '')
    return current === 'new_conversation' ? '' : current
  },
  isOwnStreaming: () => webAppChatLoading.value,
  activeRunId: chatQueueActiveRunId,
  activeMessageId: chatQueueActiveMessageId,
  probeActiveRun: probeConversationActiveRun,
  ensureMessage: async ({ runId: externalRunId, messageId }) => {
    const cid = String(selectedConversation.value || '').trim()
    if (!cid || cid === 'new_conversation') return null
    if (messages.value.some((item) => String(item.id || '') === messageId)) {
      return null
    }
    let queryText = ''
    try {
      const status = (await getChatRunStatus(externalRunId)).data as
        | { query?: string }
        | undefined
      queryText = String(status?.query || '')
    } catch {
      // 取不到原始目标时用占位文案
    }
    const placeholder = withChatRenderId(
      {
        id: messageId,
        conversation_id: cid,
        query: queryText,
        image_urls: [],
        input_parts: [],
        answer: '',
        answer_parts: [],
        artifacts: [],
        total_token_count: 0,
        latency: 0,
        agent_thoughts: [],
        suggested_questions: [],
        created_at: 0,
      },
      'external-run',
    )
    externalRunConversationId = cid
    messages.value.unshift(placeholder as never)
    await nextTick(() => scroller.value?.scrollToBottom?.())
    // **必须返回数组里的那个对象**：messages 是响应式数组，unshift 后元素被包成 Proxy；
    // 返回原始对象会让后续帧改到未托管对象上（帧收到但界面不更新，2026-12-01 实测）。
    return (messages.value[0] ?? placeholder) as unknown as Record<string, unknown>
  },
  onEvent: (event, message, state) => {
    const streamResult = applyChatStreamEvent(
      message as never,
      event as never,
      state,
    )
    if (streamResult.state.toolConfirmationPrompt) {
      toolConfirmationPrompt.value = streamResult.state.toolConfirmationPrompt
    }
    scroller.value?.scrollToBottom?.()
    return streamResult.state
  },
  onFinished: async () => {
    if (
      !externalRunConversationId ||
      externalRunConversationId !== selectedConversation.value
    ) {
      externalRunConversationId = ''
      return
    }
    try {
      await loadConversationMessagesWithPage(externalRunConversationId, true)
    } catch {
      // 保留当前内容
    }
    externalRunConversationId = ''
  },
})

const handleConfirmTool = async (id: string, remember = false) => {
  try {
    await confirmToolConfirmation(id, remember)
    // 确认即收起卡片；执行进度由对话内工具卡承载
    toolConfirmationPrompt.value = null
  } catch {
    if (toolConfirmationPrompt.value) {
      toolConfirmationPrompt.value.status = 'pending'
      toolConfirmationPrompt.value.execution_summary = '确认失败，请重试'
    }
  }
}

const handleCancelTool = async (id: string) => {
  try {
    await postToolConfirmationCancel(id)
    toolConfirmationPrompt.value = null
  } catch {
    // 取消失败时不阻塞用户体验
  }
}

const handleDismissToolConfirmation = () => {
  toolConfirmationPrompt.value = null
}

// 14.定义问题提交函数
const handleSubmitQuestion = async (question: string) => {
  // 14.1 将问题同步到query中
  query.value = question

  // 14.2 触发handleSubmit函数
  await handleSubmit()
}

// 16.开始录音处理器
const handleStartRecord = async () => {
  // barge-in：开始录音即打断当前语音播报和仍在运行的 Agent 响应。
  stopAudioStream()
  await handleStop()
  await waitForRef(webAppChatLoading)

  // 10.1 创建AudioRecorder
  recorder = new AudioRecorder()

  // 10.2 开始录音并记录录音状态
  try {
    isRecording.value = true
    await recorder.start()
    Message.success('开始录音')
  } catch {
    Message.error('录音失败，请检查麦克风权限后重试')
    isRecording.value = false
  }
}

// 17.停止录音处理器
const handleStopRecord = async () => {
  if (recorder) {
    try {
      // 11.1 等待录音停止并获取录音数据
      await recorder.stop()
      audioBlob.value = recorder.getWAVBlob()

      // 11.2 调用语音转文本处理器并将文本填充到query中
      await handleAudioToText(audioBlob.value)
      Message.success('语音转文本成功')
      query.value = text.value
      await handleStop()
      await waitForRef(webAppChatLoading)
    } catch {
      Message.error('录音失败，请检查麦克风权限后重试')
    } finally {
      isRecording.value = false // 标记为停止录音
    }
  }
}

// 18.监听选择会话变化
watch(
  () => selectedConversation.value,
  async (newValue, oldValue) => {
    if (oldValue !== undefined && newValue !== oldValue) {
      stopAudioStream()
    }

    // 15.1 判断数据的类型
    if (newValue === 'new_conversation') {
      // 15.2 点击了新会话，将消息清空
      messages.value = []
    } else if (newValue !== '') {
      await loadConversationMessagesWithPage(newValue, true)
      // 历史落定后再探测该会话是否有进行中的 run：换端/刷新进入时队列快照
      // 发现不了本端没有内存流引用的任务，不探测就只剩空助手卡。
      await externalRunStream.refreshProbe()
      await nextTick(() => {
        // 15.4 确保在视图更新完成后执行滚动操作
        scroller.value?.scrollToBottom?.()
      })
    }
  },
  { immediate: true },
)

// 17.页面挂在完毕请求数据
onMounted(async () => {
  restoreWebAppQueryDraft()

  // 16.1 提取WebApp凭证标识
  const token = String(route.params?.token)

  // 16.2 异步加载数据
  try {
    await Promise.all([loadWebApp(token), loadWebAppConversations(token)])
  } catch {
    // 错误提示由 hooks 统一处理，这里仅兜底防止未处理 Promise
  }

  // 16.3 默认新增空白会话
  addConversation()
  await nextTick(() => adjustQueryTextareaHeight())
  chatQueue.startPolling()
  // 队列变化由服务端推送唤醒（入队/认领/跨端暂停），2s 轮询降为兜底
  offRealtimeSignal = subscribeRealtimeSignal(({ signal }) => {
    if (signal === 'chat_queue' || signal === 'running_tasks') chatQueue.wakePolling()
  })
})

// 会话切换：立即同步该会话的排队队列
watch(selectedConversation, () => {
  void chatQueue.refresh()
})

// 18.页面卸载后停止播放
onUnmounted(() => {
  stopAudioStream()
  offRealtimeSignal?.()
  offRealtimeSignal = null
  chatQueue.stopPolling()
})
</script>

<template>
  <div
    class="flex min-h-screen h-full flex-col lg:flex-row"
    style="background: radial-gradient(circle at 82% 12%, rgba(255, 158, 197, 0.22), transparent 30%), radial-gradient(circle at 12% 88%, rgba(233, 30, 99, 0.1), transparent 34%), linear-gradient(180deg, var(--aicss-bg-subtle) 0%, var(--aicss-bg) 100%)"
  >
    <!-- 左侧会话记录 -->
    <div
      class="w-full lg:w-[240px] lg:shrink-0 border-b lg:border-b-0 lg:border-r border-border-c p-4 flex flex-col bg-surface/70 backdrop-blur"
    >
      <!-- 顶部应用信息 -->
      <div class="flex items-center gap-3 mb-8 shrink-0">
        <a-avatar :size="32" shape="square" :image-url="web_app?.icon" class="shrink-0" />
        <div class="flex-1 text-base font-semibold line-clamp-1 break-all text-text-2">
          <a-skeleton :loading="getWebAppLoading" animation>
            <a-skeleton-line :rows="1" :line-height="32" :line-spacing="4" />
          </a-skeleton>
          {{ web_app?.name }}
        </div>
      </div>
      <!-- 新增会话 -->
      <a-button type="primary" long class="rounded-lg mb-6 shrink-0" @click="addConversation">
        <template #icon>
          <icon-edit />
        </template>
        新增会话
      </a-button>
      <!-- 会话列表 -->
      <div class="flex-1 overflow-scroll scrollbar-w-none">
        <!-- 置顶会话 -->
        <div class="mb-4">
          <div class="text-text-2 font-semibold mb-2">置顶会话</div>
          <!-- 空白骨架屏 -->
          <a-skeleton :loading="getWebAppConversationsLoading" animation>
            <a-skeleton-line :rows="2" :line-height="32" :line-spacing="4" />
          </a-skeleton>
          <!-- 会话列表 -->
          <div class="flex flex-col gap-1">
            <div
              v-for="(conversation, idx) in pinned_conversations"
              :key="conversation.id"
              role="button"
              tabindex="0"
              @click="() => changeConversation(conversation.id)"
              @keydown.enter.prevent="() => changeConversation(conversation.id)"
              @keydown.space.prevent="() => changeConversation(conversation.id)"
              :class="`group flex items-center gap-1 h-8 leading-8 pl-3 pr-1 text-text-2 rounded-lg cursor-pointer ${selectedConversation === conversation.id ? 'bg-brand-soft !text-brand-text' : ''} hover:bg-brand-soft hover:text-brand-text`"
            >
              <icon-message class="shrink-0" />
              <div class="flex-1 line-clamp-1 break-all">{{ conversation.name }}</div>
              <a-dropdown position="br">
                <a-button
                  size="mini"
                  type="text"
                  class="!text-inherit !bg-transparent invisible group-hover:visible"
                >
                  <template #icon>
                    <icon-more />
                  </template>
                </a-button>
                <template #content>
                  <a-doption @click="() => changeIsPinned(idx, true)">取消置顶</a-doption>
                  <a-doption @click="() => updateName(idx, true)">重命名</a-doption>
                  <a-doption class="text-[color:var(--aicss-danger)]" @click="() => deleteConversation(idx, true)">
                    删除
                  </a-doption>
                </template>
              </a-dropdown>
            </div>
          </div>
          <!-- 空会话列表 -->
          <a-empty v-if="!getWebAppConversationsLoading && pinned_conversations.length === 0">
            <template #image>
              <icon-empty :size="36" />
            </template>
            暂无置顶会话
          </a-empty>
        </div>
        <!-- 对话列表 -->
        <div class="mb-4">
          <div class="text-text-2 font-semibold mb-2">对话列表</div>
          <!-- 空白骨架屏 -->
          <a-skeleton :loading="getWebAppConversationsLoading" animation>
            <a-skeleton-line :rows="2" :line-height="32" :line-spacing="4" />
          </a-skeleton>
          <!-- 会话列表 -->
          <div class="flex flex-col gap-1">
            <div
              v-if="newConversation"
              role="button"
              tabindex="0"
              :class="`group flex items-center gap-1 h-8 leading-8 pl-3 pr-1 text-text-2 rounded-lg cursor-pointer ${selectedConversation === 'new_conversation' ? 'bg-brand-soft !text-brand-text' : ''} hover:bg-brand-soft hover:text-brand-text`"
              @click="() => changeConversation('new_conversation')"
              @keydown.enter.prevent="() => changeConversation('new_conversation')"
              @keydown.space.prevent="() => changeConversation('new_conversation')"
            >
              <icon-message class="shrink-0" />
              <div class="flex-1 line-clamp-1 break-all">{{ newConversation.name }}</div>
            </div>
            <div
              v-for="(conversation, idx) in unpinned_conversations"
              :key="conversation.id"
              role="button"
              tabindex="0"
              @click="() => changeConversation(conversation.id)"
              @keydown.enter.prevent="() => changeConversation(conversation.id)"
              @keydown.space.prevent="() => changeConversation(conversation.id)"
              :class="`group flex items-center gap-1 h-8 leading-8 pl-3 pr-1 text-text-2 rounded-lg cursor-pointer ${selectedConversation === conversation.id ? 'bg-brand-soft !text-brand-text' : ''} hover:bg-brand-soft hover:text-brand-text`"
            >
              <icon-message class="shrink-0" />
              <div class="flex-1 line-clamp-1 break-all">{{ conversation.name }}</div>
              <a-dropdown position="br">
                <a-button
                  size="mini"
                  type="text"
                  class="!text-inherit !bg-transparent invisible group-hover:visible"
                >
                  <template #icon>
                    <icon-more />
                  </template>
                </a-button>
                <template #content>
                  <a-doption @click="() => changeIsPinned(idx, false)">置顶会话</a-doption>
                  <a-doption @click="() => updateName(idx, false)"> 重命名</a-doption>
                  <a-doption class="text-[color:var(--aicss-danger)]" @click="() => deleteConversation(idx, false)">
                    删除
                  </a-doption>
                </template>
              </a-dropdown>
            </div>
          </div>
          <!-- 空会话列表 -->
          <a-empty
            v-if="
              !newConversation &&
              !getWebAppConversationsLoading &&
              unpinned_conversations.length === 0
            "
          >
            <template #image>
              <icon-empty :size="36" />
            </template>
            暂无会话列表
          </a-empty>
        </div>
      </div>
    </div>
    <!-- 右侧对话窗口 -->
    <div class="flex-1 min-h-screen flex flex-col min-h-0">
      <!-- 顶部会话名称 -->
      <div
        class="h-16 leading-[64px] text-base font-semibold px-6 border-b border-border-c bg-surface/60 backdrop-blur text-text-2"
      >
        {{ conversation?.name }}
      </div>
      <div
        v-if="getConversationMessagesWithPageLoading && messages.length === 0"
        class="flex-1 min-h-0 px-4 sm:px-6 pt-6 w-full max-w-[600px] mx-auto"
      >
        <chat-conversation-skeleton :pair-count="6" />
      </div>
      <!-- 底部对话消息列表 -->
      <div
        v-else-if="messages.length > 0"
        class="flex-1 min-h-0 flex flex-col px-4 sm:px-6 w-full max-w-[600px] mx-auto"
      >
        <dynamic-scroller
          ref="scroller"
          :items="messages.slice().reverse()"
          :min-item-size="CHAT_MESSAGE_MIN_ITEM_SIZE"
          key-field="render_id"
          @scroll="handleScroll"
          class="flex-1 min-h-0 scrollbar-w-none"
        >
          <template v-slot="{ item, active }">
            <dynamic-scroller-item
              :key="item.render_id"
              :item="item"
              :active="active"
              :data-index="item.id"
              :size-dependencies="
                buildChatMessageSizeDependencies(item, item.id === message_id && webAppChatLoading)
              "
            >
              <div class="flex flex-col gap-6 py-6">
                <div data-human-message-anchor="true">
                  <human-message
                    :query="item.query"
                    :image_urls="item.image_urls"
                    :account="accountStore.account"
                  />
                </div>
                <ai-message
                  :message_id="item.id"
                  :enable_text_to_speech="web_app?.app_config?.text_to_speech?.enable"
                  :agent_thoughts="[]"
                  :answer="item.answer"
                  :answer_parts="item.answer_parts || []"
                  :artifacts="item.artifacts || []"
                  :app="{ name: web_app.name, icon: web_app.icon }"
                  :suggested_questions="
                    item.suggested_questions && item.suggested_questions.length > 0
                      ? item.suggested_questions
                      : item.id === message_id
                        ? suggested_questions
                        : []
                  "
                  :loading="
                    (item.id === message_id && webAppChatLoading) ||
                    (Boolean(externalRunStream.attachedMessageId.value) &&
                      item.id === externalRunStream.attachedMessageId.value)
                  "
                  :stopped="String(item.status || '') === 'stop' || Boolean(item.stopped)"
                  :latency="0"
                  :total_token_count="0"
                  @select-suggested-question="handleSubmitQuestion"
                  message_class="max-w-[513px]"
                />
              </div>
            </dynamic-scroller-item>
          </template>
        </dynamic-scroller>
      </div>
      <!-- 对话列表为空时展示的对话开场白 -->
      <div
        v-else
        class="flex-1 min-h-0 flex flex-col p-6 gap-2 items-center justify-center w-full max-w-[600px] mx-auto overflow-y-auto scrollbar-w-none"
      >
        <!-- 应用图标与名称 -->
        <div class="flex flex-col items-center gap-2">
          <a-avatar :size="48" shape="square" class="rounded-lg" :image-url="web_app?.icon" />
          <div class="text-lg text-text-2">{{ web_app?.name }}</div>
        </div>
        <!-- 对话开场白 -->
        <div
          v-if="web_app?.app_config?.opening_statement"
          class="bg-surface-2 w-full px-4 py-3 rounded-lg text-text-2"
        >
          <MarkdownContent :content="web_app?.app_config?.opening_statement" variant="compact" />
        </div>
        <!-- 开场白建议问题 -->
        <div class="flex items-center flex-wrap gap-2 w-full">
          <button
            v-for="(opening_question, idx) in openingQuestions"
            :key="idx"
            type="button"
            class="px-4 py-1.5 border border-border-c rounded-lg text-text-2 hover:bg-brand-soft hover:text-brand-text"
            @click="async () => await handleSubmitQuestion(opening_question)"
          >
            {{ opening_question }}
          </button>
        </div>
      </div>
      <!-- 对话输入框 -->
      <div class="w-full max-w-[600px] mx-auto flex flex-col shrink-0">
        <div
          v-if="toolConfirmationPrompt"
          class="w-full px-4 sm:px-6 pb-2 flex justify-center"
        >
          <ToolConfirmationCard
            :prompt="toolConfirmationPrompt"
            @confirm="handleConfirmTool"
            @cancel="handleCancelTool"
            @dismiss="handleDismissToolConfirmation"
          />
        </div>
        <!-- 顶部输入框 -->
        <div class="px-4 sm:px-6">
          <chat-composer
            v-model="query"
            draft-key="web-app"
            :textarea-ref-setter="setQueryTextareaRef"
            :file-input-ref-setter="setFileInputRef"
            :image-urls="image_urls"
            :show-image-previews="true"
            :show-upload-button="true"
            :show-voice-button="can_speech_to_text"
            :upload-loading="uploadFileLoading"
            :submit-loading="webAppChatLoading"
            :streaming="webAppChatLoading"
            :audio-to-text-loading="audioToTextLoading"
            :is-recording="isRecording"
            :is-input-breathing="isInputBreathing"
            :allow-submit-while-streaming="true"
            :queued-messages="chatQueueItems"
            :queue-paused="chatQueuePaused"
            :queue-claiming="chatQueueClaiming"
            :queue-active="Boolean(chatQueueActiveRunId)"
            clear-title="新增会话"
            :placeholder="`给 &quot;${web_app?.name ?? '聊天机器人'}&quot; 发送消息`"
            @clear="addConversation"
            @upload="triggerFileInput"
            @file-change="(event) => handleFileChange(event)"
            @input="() => adjustQueryTextareaHeight()"
            @keydown="(event) => handleQueryKeydown(event)"
            @remove-image="
              (index) => {
                image_urls.splice(index, 1)
              }
            "
            @start-record="handleStartRecord"
            @stop-record="handleStopRecord"
            @stop="() => handleStop()"
            @remove-queued="chatQueue.remove"
            @resume-queue="chatQueue.resume"
            @submit="handleSubmit"
          />
          <ChatSubmitChoiceModal
            :visible="chatQueueChoiceVisible"
            @queue="handleQueueChoice"
            @interrupt="handleQueueInterrupt"
          />
        </div>
        <!-- 底部提示信息 -->
        <div class="text-center text-muted text-xs py-4">
          内容由AI生成，无法确保真实准确，仅供参考
        </div>
      </div>
    </div>
    <!-- 修改会话名字模态窗 -->
    <update-name-modal
      v-model:visible="updateConversationNameModalVisible"
      v-model:conversation_id="updateConversationNameId"
      :success_callback="successUpdateNameCallback"
    />
    <user-recycle-bin-delete-modal
      :visible="conversationDeleteTarget !== null"
      :resource-name="conversationDeleteTarget?.name"
      :loading="conversationDeleteLoading"
      :hint="$t('userRecycleBin.deleteHint')"
      @update:visible="(v) => !v && (conversationDeleteTarget = null)"
      @confirm="confirmDeleteConversation"
    />
  </div>
</template>

<style scoped></style>
