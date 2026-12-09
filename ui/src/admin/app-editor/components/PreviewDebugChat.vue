<script setup lang="ts">
import AiDynamicBackground from '@/shared/components/AiDynamicBackground.vue'
import AiMessage from '@/shared/components/AiMessage.vue'
import ChatComposer from '@/shared/components/ChatComposer.vue'
import ChatSubmitChoiceModal from '@/shared/components/ChatSubmitChoiceModal.vue'
import ToolConfirmationCard from '@/shared/components/ToolConfirmationCard.vue'
import ChatClarifyCard from '@/shared/components/chat/ChatClarifyCard.vue'
import type { ClarifyOption, MemoryClarifyPrompt } from '@/shared/models/memory-clarify'
import RoutingDecisionCard from '@/admin/components/RoutingDecisionCard.vue'
import HumanMessage from '@/shared/components/HumanMessage.vue'
import ScrollNavigator from '@/admin/components/ScrollNavigation/ScrollNavigator.vue'
import ChatConversationSkeleton from '@/shared/components/skeletons/ChatConversationSkeleton.vue'
import { useGenerateSuggestedQuestions } from '@/shared/hooks/use-ai'
import { useChatAttachments } from '@/shared/hooks/use-chat-attachments'
import { useChatQueryInput } from '@/shared/hooks/use-chat-query-input'
import { useChatQueue } from '@/shared/hooks/use-chat-queue'
import { useExternalRunStream } from '@/shared/hooks/use-external-run-stream'
import { probeConversationActiveRun } from '@/shared/utils/active-run'
import { waitForIdleOrTimeout } from '@/shared/utils/wait-for-idle'
import { connectRunStream, isSyntheticFrame } from '@/shared/utils/run-stream'
import { adminChatQueueApi, chatQueueApi, type ChatQueueItem } from '@/shared/services/chat-queue'
import {
  getAdminChatRunStatus,
  getChatRunStatus,
  stopAdminChatRun,
  stopChatRun,
} from '@/shared/services/assistant-agent'
import {
  useDebugChat,
  useDeleteDebugConversation,
  useGetDebugConversationMessagesWithPage,
  useStopDebugChat,
} from '@/admin/hooks/use-app'
import { useAudioPlayer, useAudioToText, waitForRef } from '@/shared/hooks/use-audio'
import {
  confirmToolConfirmation,
  postToolConfirmationCancel,
} from '@/shared/services/tool-confirmation'
import type { RoutingDecision } from '@/shared/models/orchestration'
import { useAccountStore } from '@/shared/stores/account'
import { getErrorMessage } from '@/shared/utils/error'
import { Message } from '@arco-design/web-vue'
import AudioRecorder from 'js-audio-recorder'
import { computed, nextTick, onMounted, onUnmounted, type PropType, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { DynamicScroller, DynamicScrollerItem } from 'vue-virtual-scroller'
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
import 'vue-virtual-scroller/dist/vue-virtual-scroller.css'

// 1.定义自定义组件所需数据
const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const SPACE_APP_DEBUG_QUERY_DRAFT_STORAGE_KEY_PREFIX = 'draft:space-apps:debug-query'
const props = defineProps({
  app: {
    type: Object,
    default: () => {
      return {}
    },
    required: true,
  },
  suggested_after_answer: {
    type: Object as PropType<{ enable: boolean }>,
    default: () => {
      return { enable: true }
    },
    required: true,
  },
  opening_statement: { type: String, default: '', required: true },
  opening_questions: { type: Array as PropType<string[]>, default: () => [], required: true },
  capabilities: {
    type: Object as PropType<Record<string, unknown>>,
    default: () => {
      return {}
    },
    required: false,
  },
  text_to_speech: {
    type: Object,
    default: () => {
      return {
        enable: true,
        auto_play: true,
        voice: 'alex',
      }
    },
    required: false,
  },
  adminMode: {
    type: Boolean,
    default: false,
  },
})
const {
  query,
  queryTextareaRef,
  adjustQueryTextareaHeight,
  restoreQueryDraft: restoreSpaceAppDebugQueryDraft,
} = useChatQueryInput({
  getDraftKey: () =>
    `${SPACE_APP_DEBUG_QUERY_DRAFT_STORAGE_KEY_PREFIX}:${String(route.params?.app_id ?? '')}`,
  minHeight: 32,
  maxHeight: 96,
})
const image_urls = ref<string[]>([])
const audio_urls = ref<string[]>([])
const video_urls = ref<string[]>([])
const documentKeys = ref<string[]>([])
const documentNames = ref<string[]>([])
const fileInput = ref<HTMLInputElement | null>(null)
const setQueryTextareaRef = (element: HTMLTextAreaElement | null) => {
  queryTextareaRef.value = element
}
const setFileInputRef = (element: HTMLInputElement | null) => {
  fileInput.value = element
}
const isRecording = ref(false) // 是否正在录音
const audioBlob = ref<Blob | null>(null) // 录音后音频的blob
type RecorderLike = {
  start: () => Promise<unknown>
  stop: () => void | Promise<unknown>
  getWAVBlob: () => Blob
}
let recorder: RecorderLike | null = null // RecordRTC实例
const message_id = ref('')
const task_id = ref('')
type ScrollerLike = {
  $el?: HTMLElement
  scrollToBottom?: () => void
  scrollToItem?: (index: number) => void
  forceUpdate?: (clear?: boolean) => void
}
const scroller = ref<ScrollerLike | null>(null)
const scrollHeight = ref(0)
const shouldAutoScrollToBottom = ref(true)
const isStreamingResponse = ref(false)
const isRouteMessageFocusActive = ref(false)
const routeMessageFocusRequestId = ref(0)
const selectedConversationId = ref(String(route.query.conversation_id || '').trim())
const routingDecision = ref<RoutingDecision | null>(null)
const orchestratorReject = ref<{ reason: string; message: string } | null>(null)
const toolConfirmationPrompt = ref<ToolConfirmationPrompt | null>(null)
const accountStore = useAccountStore()
const {
  loading: deleteDebugConversationLoading, //
  handleDeleteDebugConversation,
} = useDeleteDebugConversation({ admin: props.adminMode })
const {
  loading: getDebugConversationMessagesWithPageLoading,
  messages,
  paginator,
  loadDebugConversationMessages,
} = useGetDebugConversationMessagesWithPage({ admin: props.adminMode })
const { loading: debugChatLoading, handleDebugChat } = useDebugChat({ admin: props.adminMode })
const { handleStopDebugChat } = useStopDebugChat({
  admin: props.adminMode,
})

// 对话排队：管理端调试走 /admin 前缀的同一队列服务（admin token 不能访问用户端接口）。
const chatQueue = useChatQueue({
  scope: props.adminMode ? 'admin-app-debug' : 'app-debug',
  enableClientDispatch: false,
  pollIntervalMs: 2000,
  getConversationId: () => selectedConversationId.value,
  isRunning: () => debugChatLoading.value,
  sendQueued: (item) => sendQueuedMessage(item),
  onError: (message) => Message.warning(message),
  api: props.adminMode
    ? adminChatQueueApi(String(props.app?.id || ''))
    : chatQueueApi,
})
const {
  items: chatQueueItems,
  paused: chatQueuePaused,
  claiming: chatQueueClaiming,
  choiceVisible: chatQueueChoiceVisible,
  activeRunId: chatQueueActiveRunId,
  activeMessageId: chatQueueActiveMessageId,
  activeQueueQuery: chatQueueActiveQuery,
} = chatQueue
let userStopped = false
const activeRunId = ref('')
// 平台级 App（props.app.account_id 为空）在管理端调试时必须指定执行账号，
// 否则后端拒绝（「该应用为平台级资源（无归属账号），调试对话请指定
// debug_account_id」）。历史实现没有这个入口，管理员点了调试永远拿不到回复。
const debugAccountId = ref('')
const debugAccountOptions = ref<Array<{ label: string; value: string }>>([])
const isPlatformApp = computed(
  () => props.adminMode && !String((props.app as Record<string, unknown>)?.account_id || ''),
)
onMounted(async () => {
  if (!isPlatformApp.value) return
  try {
    const { listCustomerUsers } = await import('@/admin/services/admin-customer-users')
    const res = await listCustomerUsers({ current_page: 1, page_size: 50 })
    debugAccountOptions.value = ((res as { list?: Array<Record<string, unknown>> })?.list || []).map(
      (item) => ({
        label:
          [item.name, item.email].filter(Boolean).join(' · ') ||
          String(item.username || item.id || ''),
        value: String(item.id || ''),
      }),
    )
  } catch {
    debugAccountOptions.value = []
  }
})
const { suggested_questions, handleGenerateSuggestedQuestions } = useGenerateSuggestedQuestions()
const { loading: audioToTextLoading, text, handleAudioToText } = useAudioToText()
const { startAudioStream, stopAudioStream } = useAudioPlayer()
// 附件：`+` 一个入口收全部类型（与用户端主对话同一实现）
const {
  imageUploadLoading: uploadFileLoading,
  audioUploadLoading: audioUploadFileLoading,
  videoUploadLoading: videoUploadFileLoading,
  handleFiles: uploadAttachmentFiles,
} = useChatAttachments({
  imageUrls: image_urls,
  audioUrls: audio_urls,
  videoUrls: video_urls,
  documentKeys,
  documentNames,
  preferLocalDocuments: true,
  chunkedLargeDocuments: true,
  onUploadFailed: (file, error) => {
    Message.error(
      `${t('chat.composer.uploadFailedNamed', { name: file.name })}：${String(
        (error as { message?: string })?.message || '',
      )}`,
    )
  },
})

const triggerFileInput = () => fileInput.value?.click()

const handleAttachmentChange = async (event: Event) => {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
  const { rejections } = await uploadAttachmentFiles(files)
  for (const reason of rejections) {
    if (reason.code === 'too_large') {
      Message.warning(
        t('chat.composer.fileTooLarge', { name: reason.name, limit: reason.limitMb }),
      )
    } else if (reason.code === 'too_many') {
      const kindLabel = t(
        `chat.composer.attachmentKind${reason.kind.charAt(0).toUpperCase()}${reason.kind.slice(1)}`,
      )
      Message.warning(
        t('chat.composer.fileCountLimit', { kind: kindLabel, limit: reason.limit }),
      )
    } else {
      Message.warning(
        t('chat.composer.unsupportedType', { extension: reason.extension || '未知' }),
      )
    }
  }
}
type ImageInputCapability = {
  enabled?: boolean
}
const canImageInput = computed(() => {
  const imageInput = props.capabilities?.image_input
  return imageInput !== null && typeof imageInput === 'object' && (imageInput as ImageInputCapability).enabled === true
})

const normalizeConversationId = (value: unknown) => String(value || '').trim()
const normalizeMessageId = (value: unknown) => String(value || '').trim()

const emitRecentConversationsRefresh = () => {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new CustomEvent('recent-conversations:refresh'))
}

const syncRouteContext = async (conversation_id: string, target_message_id: string = '') => {
  const normalizedConversationId = normalizeConversationId(conversation_id)
  const normalizedMessageId = normalizeMessageId(target_message_id)
  const currentConversationId = normalizeConversationId(route.query.conversation_id)
  const currentMessageId = normalizeMessageId(route.query.message_id)

  if (
    normalizedConversationId === currentConversationId &&
    normalizedMessageId === currentMessageId
  ) {
    return
  }

  const query = { ...route.query }
  if (normalizedConversationId) {
    query.conversation_id = normalizedConversationId
  } else {
    delete query.conversation_id
  }

  if (normalizedMessageId) {
    query.message_id = normalizedMessageId
  } else {
    delete query.message_id
  }

  await router.replace({
    path: `/space/apps/${String(route.params?.app_id ?? '')}`,
    query,
  })
}

const loadConversationMessages = async (init: boolean = false) => {
  await loadDebugConversationMessages(
    String(route.params?.app_id),
    init,
    selectedConversationId.value,
  )
  // 历史加载完成后恢复「进行中的 run」（与用户端同一机制）
  await externalRunStream.refreshProbe()
}

const getRenderedMessageIndex = (targetMessageId: string) => {
  const normalizedMessageId = normalizeMessageId(targetMessageId)
  if (!normalizedMessageId) return -1

  return messages.value
    .slice()
    .reverse()
    .findIndex((item) => normalizeMessageId(item.id) === normalizedMessageId)
}

const waitForAnimationFrame = async () => {
  if (typeof requestAnimationFrame !== 'function') {
    return
  }

  await new Promise<void>((resolve) => {
    requestAnimationFrame(() => resolve())
  })
}

const waitForScrollerLayout = async () => {
  await nextTick()
  await waitForAnimationFrame()
  await nextTick()
  await waitForAnimationFrame()
}

const scrollToMessage = async (targetMessageId: string) => {
  const normalizedMessageId = normalizeMessageId(targetMessageId)
  if (!normalizedMessageId) return false

  const targetIndex = getRenderedMessageIndex(normalizedMessageId)
  if (targetIndex < 0) return false

  const resolveTargetElement = () => {
    const scrollerElement = scroller.value?.$el as HTMLElement | undefined
    if (!scrollerElement) return null

    const targetElements = Array.from(
      scrollerElement.querySelectorAll(`[data-index="${normalizedMessageId}"]`),
    ) as HTMLElement[]

    return (
      targetElements.find((element) => {
        const itemView = element.closest('.vue-recycle-scroller__item-view') as HTMLElement | null
        if (!itemView) return false

        const transform = String(itemView.style.transform ?? '')
        if (transform.includes('-9999')) {
          return false
        }

        const itemRect = itemView.getBoundingClientRect()
        const scrollerRect = scrollerElement.getBoundingClientRect()
        const hasMeasurableLayout =
          itemRect.width > 0 ||
          itemRect.height > 0 ||
          scrollerRect.width > 0 ||
          scrollerRect.height > 0

        if (!hasMeasurableLayout) {
          return true
        }

        return (
          itemRect.bottom > scrollerRect.top &&
          itemRect.top < scrollerRect.bottom &&
          itemRect.right > scrollerRect.left &&
          itemRect.left < scrollerRect.right
        )
      }) ?? null
    )
  }

  const performScroll = async (attempt: number) => {
    if (attempt > 0 && typeof scroller.value?.forceUpdate === 'function') {
      scroller.value.forceUpdate()
    }
    if (typeof scroller.value?.scrollToItem === 'function') {
      scroller.value.scrollToItem(targetIndex)
    }
    await waitForScrollerLayout()
    return resolveTargetElement()
  }

  let targetElement: HTMLElement | null = null
  for (let attempt = 0; attempt < 3; attempt += 1) {
    targetElement = await performScroll(attempt)
    if (targetElement) {
      return true
    }
  }

  return false
}

const focusRouteMessageIfNeeded = async () => {
  const targetMessageId = normalizeMessageId(route.query.message_id)
  if (!targetMessageId) return false

  const targetConversationId = normalizeConversationId(
    route.query.conversation_id || selectedConversationId.value,
  )
  if (!targetConversationId) return false

  const focusRequestId = routeMessageFocusRequestId.value + 1
  routeMessageFocusRequestId.value = focusRequestId
  isRouteMessageFocusActive.value = true

  const isFocusRequestStillValid = () => {
    return (
      routeMessageFocusRequestId.value === focusRequestId &&
      normalizeConversationId(route.query.conversation_id) === targetConversationId &&
      normalizeConversationId(selectedConversationId.value) === targetConversationId &&
      normalizeMessageId(route.query.message_id) === targetMessageId
    )
  }

  try {
    if (getRenderedMessageIndex(targetMessageId) >= 0 && (await scrollToMessage(targetMessageId))) {
      return true
    }

    while (isFocusRequestStillValid() && paginator.value.current_page <= paginator.value.total_page) {
      const beforePage = paginator.value.current_page
      await loadConversationMessages(false)

      if (!isFocusRequestStillValid()) {
        return false
      }

      if (await scrollToMessage(targetMessageId)) {
        return true
      }

      if (paginator.value.current_page === beforePage) {
        break
      }
    }

    return false
  } catch {
    return false
  } finally {
    if (routeMessageFocusRequestId.value === focusRequestId) {
      isRouteMessageFocusActive.value = false
    }
  }
}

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

// 2.定义保存滚动高度函数
const saveScrollHeight = () => {
  const scrollerElement = scroller.value?.$el as HTMLElement | undefined
  if (!scrollerElement) return
  scrollHeight.value = scrollerElement.scrollHeight
}

// 3.定义还原滚动高度函数
const restoreScrollPosition = () => {
  const scrollerElement = scroller.value?.$el as HTMLElement | undefined
  if (!scrollerElement) return
  scrollerElement.scrollTop = scrollerElement.scrollHeight - scrollHeight.value
}

const scrollChatToBottom = () => {
  if (!scroller.value) return
  const scrollerElement = scroller.value?.$el as HTMLElement | undefined
  if (!scrollerElement) return
  if (typeof scroller.value.scrollToBottom === 'function') {
    scroller.value.scrollToBottom()
  }
  scrollerElement.scrollTop = scrollerElement.scrollHeight
}

let scrollToBottomScheduled = false
let autoScrollTicker: number | null = null

const stopAutoScrollTicker = () => {
  if (typeof window === 'undefined') return
  if (autoScrollTicker === null) return
  window.clearInterval(autoScrollTicker)
  autoScrollTicker = null
}

const startAutoScrollTicker = () => {
  if (typeof window === 'undefined') return
  if (autoScrollTicker !== null) return

  autoScrollTicker = window.setInterval(() => {
    if (!isStreamingResponse.value || !shouldAutoScrollToBottom.value) {
      stopAutoScrollTicker()
      return
    }
    scrollChatToBottom()
  }, 80)
}

const scheduleScrollToBottom = () => {
  if (!shouldAutoScrollToBottom.value) return
  if (scrollToBottomScheduled) return
  scrollToBottomScheduled = true

  const flushScrollToBottom = () => {
    scrollToBottomScheduled = false
    if (!scroller.value || !shouldAutoScrollToBottom.value) return

    nextTick(() => {
      if (!shouldAutoScrollToBottom.value) return
      scrollChatToBottom()
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => {
          if (!shouldAutoScrollToBottom.value) return
          scrollChatToBottom()
        })
      }
    })
  }

  if (typeof requestAnimationFrame === 'function') {
    requestAnimationFrame(flushScrollToBottom)
    return
  }
  setTimeout(flushScrollToBottom, 16)
}

const handleScrollerWheel = (event: WheelEvent) => {
  if (!isStreamingResponse.value) return
  const hasScrollDelta = Math.abs(event.deltaX) > 0 || Math.abs(event.deltaY) > 0
  if (!hasScrollDelta) return
  shouldAutoScrollToBottom.value = false
  stopAutoScrollTicker()
}

// 4.定义滚动函数
const handleScroll = async (event: UIEvent) => {
  const { scrollTop } = event.target as HTMLElement
  if (
    scrollTop <= 0 &&
    !isStreamingResponse.value &&
    !isRouteMessageFocusActive.value &&
    !getDebugConversationMessagesWithPageLoading.value
  ) {
    saveScrollHeight()
    await loadConversationMessages(false)
    await nextTick()
    restoreScrollPosition()
  }
}

// 5.定义输入框提交函数
const clarifyPrompt = ref<MemoryClarifyPrompt | null>(null)

const handleSubmit = async () => {
  userStopped = false
  activeRunId.value = ''
  // 5.1 检测是否录入了query，如果没有则结束
  if (query.value.trim() === '') {
    Message.warning(t('appStudio.debug.emptyQuery'))
    return
  }

  // 5.2 检测上次提问是否结束：运行中提交弹「立即发送（打断）/ 排队等待」
  if (debugChatLoading.value) {
    chatQueue.openChoice({ query: query.value.trim(), imageUrls: [...image_urls.value] })
    return
  }
  if (image_urls.value.length > 0 && !canImageInput.value) {
    Message.warning(t('appStudio.debug.imageInputUnsupported'))
    return
  }

  // 5.3 满足条件，处理正式提问的前置工作，涵盖：清空建议问题、删除消息id、任务id
  suggested_questions.value = []
  message_id.value = ''
  task_id.value = ''
  routingDecision.value = null
  orchestratorReject.value = null
  shouldAutoScrollToBottom.value = true
  stopAudioStream()

  // 5.4 往消息列表中添加基础人类消息
  messages.value.unshift(withChatRenderId({
    id: '',
    conversation_id: '',
    query: query.value,
    image_urls: image_urls.value,
    audio_urls: [...audio_urls.value],
    video_urls: [...video_urls.value],
    input_parts: [],
    answer: '',
    answer_parts: [],
    artifacts: [],
    total_token_count: 0,
    latency: 0,
    agent_thoughts: [],
    created_at: 0,
    suggested_questions: [],
  }, 'space-app-debug'))
  await nextTick(() => {
    startAutoScrollTicker()
    scrollChatToBottom()
  })

  // 5.5 初始化推理过程数据，并清空输入数据
  clarifyPrompt.value = null
  let streamState: StreamState = {
    position: 0,
    message_id: message_id.value,
    task_id: task_id.value,
    conversation_id: selectedConversationId.value,
    billingEvents: [],
  }
  const requestStartAt = Date.now()
  isStreamingResponse.value = true
  const humanQuery = query.value
  const humanImageUrls = image_urls.value
  const humanAttachments = {
    audio_urls: [...audio_urls.value],
    video_urls: [...video_urls.value],
    file_urls: [...documentKeys.value],
  }
  query.value = ''
  image_urls.value = []
  audio_urls.value = []
  video_urls.value = []
  documentKeys.value = []
  documentNames.value = []

  // 5.6 调用hooks发起请求（断网后按游标断点续传）
  let consumedFrames = 0
  const handleStreamEvent = (event_response: Record<string, unknown>) => {
        if (!isSyntheticFrame(event_response)) consumedFrames += 1
        const currentMessage = messages.value[0] as StreamMessage | undefined
        if (!currentMessage) return

        const streamResult = applyChatStreamEvent(currentMessage, event_response, streamState)
        streamState = streamResult.state
        if (streamResult.state.clarifyPrompt) {
          clarifyPrompt.value = streamResult.state.clarifyPrompt
        }

        if (streamResult.state.routingDecision && !routingDecision.value) {
          routingDecision.value = streamResult.state.routingDecision
        }
        if (streamResult.state.orchestratorReject && !orchestratorReject.value) {
          orchestratorReject.value = streamResult.state.orchestratorReject
          Message.error(
            streamResult.state.orchestratorReject.message ||
              streamResult.state.orchestratorReject.reason,
          )
        }

        if (streamResult.state.toolConfirmationPrompt) {
          toolConfirmationPrompt.value = streamResult.state.toolConfirmationPrompt
        }

        if (message_id.value === '' && streamResult.state.message_id) {
          task_id.value = streamResult.state.task_id
          message_id.value = streamResult.state.message_id

          const latestConversationId = normalizeConversationId(streamResult.state.conversation_id)
          if (latestConversationId) {
            selectedConversationId.value = latestConversationId
            void syncRouteContext(latestConversationId, streamResult.state.message_id)
            emitRecentConversationsRefresh()
          }
        }

        if (streamResult.didUpdate) {
          scheduleScrollToBottom()
        }
  }

  try {
    await handleDebugChat(
      props.app?.id,
      humanQuery,
      humanImageUrls,
      selectedConversationId.value,
      handleStreamEvent,
      debugAccountId.value,
      humanAttachments,
    )
  } catch {
    if (activeRunId.value && !userStopped) {
      // run 已创建：按游标断点续传（管理端走 /admin/chat-runs 流）
      const resumed = await connectRunStream({
        runId: activeRunId.value,
        after: consumedFrames,
        onEvent: handleStreamEvent,
        onCursor: (cursor) => {
          consumedFrames = cursor
        },
        streamUrl: props.adminMode
          ? (id: string) => `/admin/chat-runs/${encodeURIComponent(id)}/stream`
          : undefined,
        getStatus: props.adminMode
          ? async (id: string) => {
              const response = await getAdminChatRunStatus(id)
              return (response.data as { status?: string }) || null
            }
          : undefined,
      })
      if (resumed.reason === 'exhausted' || resumed.reason === 'gone') {
        Message.warning(t('chat.streamInterrupted'))
      }
    }
  } finally {
    isStreamingResponse.value = false
    stopAutoScrollTicker()
    const requestDurationMs = Math.max(Date.now() - requestStartAt, 0)
    normalizeMessageMetrics(messages.value[0] as MessageMetrics, requestDurationMs)
  }

  // 5.7 判断是否开启建议问题生成，如果开启了则发起api请求获取数据
  if (props.suggested_after_answer.enable && message_id.value) {
    handleGenerateSuggestedQuestions(message_id.value)
    setTimeout(() => scheduleScrollToBottom(), 100)
  }

  // 5.8 检测是否自动播放，如果是则调用hooks播放音频
  if (props.text_to_speech.enable && props.text_to_speech.auto_play && message_id.value) {
    startAudioStream(message_id.value)
  }

  // 队列驱动：本轮结束自动发送下一条；用户停止不自动续跑。
  chatQueue.notifyRoundFinished({ stoppedByUser: userStopped })
}

/* ---------------- 对话排队 ---------------- */

const sendQueuedMessage = (item: ChatQueueItem): boolean => {
  if (debugChatLoading.value) return false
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
  const idle = await waitForIdleOrTimeout(() => debugChatLoading.value, 8000)
  if (!idle) debugChatLoading.value = false
  await chatQueue.resume()
  await handleSubmit()
}

// 服务端派发的排队任务：逐字接管。
let externalRunConversationId = ''

const externalRunStream = useExternalRunStream({
  getConversationId: () => selectedConversationId.value,
  isOwnStreaming: () => debugChatLoading.value,
  activeRunId: chatQueueActiveRunId,
  activeMessageId: chatQueueActiveMessageId,
  probeActiveRun: probeConversationActiveRun,
  ensureMessage: async ({ runId: externalRunId, messageId }) => {
    const cid = String(selectedConversationId.value || '').trim()
    if (!cid) return null
    const existing = messages.value.find(
      (item) => String(item.id || '') === messageId,
    )
    if (existing) {
      // 历史里已有这条消息：清空已落库进度，由 after=0 回放重建（否则看不到进行中的步骤）
      ;(existing as { agent_thoughts?: unknown[] }).agent_thoughts = []
      return existing as unknown as Record<string, unknown>
    }
    let queryText = ''
    try {
      const response = props.adminMode
        ? await getAdminChatRunStatus(externalRunId)
        : await getChatRunStatus(externalRunId)
      queryText = String((response.data as { query?: string })?.query || '')
    } catch {
      // 取不到原始目标时用占位文案
    }
    const placeholder = withChatRenderId(
      {
        id: messageId,
        conversation_id: cid,
        query: queryText,
        image_urls: [],
        audio_urls: [],
        video_urls: [],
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
    await nextTick()
    startAutoScrollTicker()
    scrollChatToBottom()
    // **必须返回数组里的那个对象**：messages 是响应式数组，unshift 后元素被包成 Proxy；
    // 返回原始对象会让后续帧改到未托管对象上（帧收到但界面不更新）。
    return (messages.value[0] ?? placeholder) as unknown as Record<string, unknown>
  },
  onEvent: (event, message, state) => {
    const streamResult = applyChatStreamEvent(
      message as never,
      event as never,
      state,
    )
    if (streamResult.didUpdate) {
      if (streamResult.state.toolConfirmationPrompt) {
        toolConfirmationPrompt.value = streamResult.state.toolConfirmationPrompt
      }
      if (streamResult.state.clarifyPrompt) {
        clarifyPrompt.value = streamResult.state.clarifyPrompt
      }
      scheduleScrollToBottom()
    }
    return streamResult.state
  },
  onFinished: async () => {
    if (
      !externalRunConversationId ||
      externalRunConversationId !== selectedConversationId.value
    ) {
      externalRunConversationId = ''
      return
    }
    try {
      await loadConversationMessages(true)
    } catch {
      // 保留当前内容
    }
    externalRunConversationId = ''
  },
})

// 6.定义停止调试会话函数
const handleStop = async (options: { pauseQueue?: boolean } = {}) => {
  const targetRunId = activeRunId.value || String(chatQueueActiveRunId.value || '')
  // 6.1 没有 run 且没有任务 id / 未在加载中：直接停止
  if (!targetRunId && (task_id.value === '' || !debugChatLoading.value)) return
  const pauseQueue = options.pauseQueue !== false
  userStopped = true
  if (pauseQueue) void chatQueue.pause()

  // 6.2 优先按 run 取消（run 化后的统一停止语义）
  if (targetRunId) {
    try {
      if (props.adminMode) {
        await stopAdminChatRun(targetRunId, { pauseQueue })
      } else {
        await stopChatRun(targetRunId, { pauseQueue })
      }
    } catch {
      // 任务可能刚好自然结束
    }
    return
  }
  await handleStopDebugChat(props.app?.id, task_id.value)
}

const handleClearConversation = async () => {
  // 1.先调用停止响应接口
  await handleStop()

  // 2.调用api接口清空会话
  await handleDeleteDebugConversation(props.app?.id)

  // 3.重置路由会话上下文并重新加载数据
  selectedConversationId.value = ''
  message_id.value = ''
  await syncRouteContext('', '')
  await loadConversationMessages(true)
  emitRecentConversationsRefresh()
}

const handleConfirmTool = async (id: string, remember = false) => {
  try {
    await confirmToolConfirmation(id, remember)
    // 确认即收起卡片；执行进度由对话内工具卡承载
    toolConfirmationPrompt.value = null
  } catch {
    // 确认失败时保留卡片并恢复为可操作状态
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

// 7.定义问题提交函数
const handleSubmitQuestion = async (question: string) => {
  // 1.将问题同步到query中
  query.value = question

  // 2.触发handleSubmit函数
  await handleSubmit()
}

// 模糊提问澄清：与用户端同一组件；选 A/B 直接发送，选自定义回填原问题
const handleSelectClarify = async (option: ClarifyOption) => {
  const prompt = clarifyPrompt.value
  if (!prompt) return
  const text = t('memory.clarify.sendAbout', {
    label: option.label,
    query: prompt.query || '',
  })
  clarifyPrompt.value = null
  await handleSubmitQuestion(text)
}

const handleCustomClarify = () => {
  const prompt = clarifyPrompt.value
  clarifyPrompt.value = null
  if (prompt?.query) query.value = prompt.query
}

// 10.开始录音处理器
const handleStartRecord = async () => {
  // barge-in：开始录音即打断当前语音播报和仍在运行的 Agent 响应。
  stopAudioStream()
  await handleStop()
  await waitForRef(debugChatLoading)

  // 10.1 创建AudioRecorder
  recorder = new AudioRecorder()
  const currentRecorder = recorder

  // 10.2 开始录音并记录录音状态
  try {
    isRecording.value = true
    await currentRecorder.start()
    Message.success(t('appStudio.debug.recordingStarted'))
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('appStudio.debug.recordingFailed')))
    isRecording.value = false
  }
}

// 11.停止录音处理器
const handleStopRecord = async () => {
  const currentRecorder = recorder
  if (currentRecorder) {
    try {
      // 11.1 等待录音停止并获取录音数据
      await currentRecorder.stop()
      audioBlob.value = currentRecorder.getWAVBlob()

      // 11.2 调用语音转文本处理器并将文本填充到query中
      await handleAudioToText(audioBlob.value)
      Message.success(t('appStudio.debug.audioToTextSuccess'))
      query.value = text.value
      await handleStop()
      await waitForRef(debugChatLoading)
    } catch (error: unknown) {
      Message.error(getErrorMessage(error, t('appStudio.debug.recordingFailed')))
    } finally {
      isRecording.value = false // 标记为停止录音
    }
  }
}

// 10.页面DOM加载完毕时初始化数据
onMounted(async () => {
  restoreSpaceAppDebugQueryDraft()
  selectedConversationId.value = normalizeConversationId(route.query.conversation_id)
  await loadConversationMessages(true)
  const hasFocusedTargetMessage = await focusRouteMessageIfNeeded()
  await nextTick()
  // 指定了message_id时优先定位上下文，否则默认滚动到底部
  if (!hasFocusedTargetMessage) {
    scrollChatToBottom()
  }
  adjustQueryTextareaHeight()
  chatQueue.startPolling()
})

watch(
  () => route.query.conversation_id,
  async (newValue, oldValue) => {
    const newConversationId = normalizeConversationId(newValue)
    const oldConversationId = normalizeConversationId(oldValue)
    if (newConversationId === oldConversationId) return
    if (isStreamingResponse.value) return

    selectedConversationId.value = newConversationId
    await loadConversationMessages(true)
    const hasFocusedTargetMessage = await focusRouteMessageIfNeeded()
    if (!hasFocusedTargetMessage) {
      await nextTick(() => scrollChatToBottom())
    }
  },
)

watch(
  () => route.query.message_id,
  (newValue, oldValue) => {
    const newMessageId = normalizeMessageId(newValue)
    const oldMessageId = normalizeMessageId(oldValue)
    if (!newMessageId || newMessageId === oldMessageId) return
    void focusRouteMessageIfNeeded()
  },
)

// 11.页面卸载后停止播放
onUnmounted(() => {
  isStreamingResponse.value = false
  stopAutoScrollTicker()
  stopAudioStream()
  chatQueue.stopPolling()
})
</script>

<template>
  <div class="space-apps-debug-chat relative h-full min-h-0 overflow-hidden">
    <div class="space-apps-debug-chat__ambient absolute inset-0 pointer-events-none">
      <AiDynamicBackground
        className="space-apps-debug-chat__background"
        intensity="low"
        :showParticles="false"
        :showGrid="false"
      />
    </div>
    <div class="space-apps-debug-chat__veil absolute inset-0 pointer-events-none"></div>

    <scroll-navigator
      :show-scroll-to-top-button="false"
      class="relative z-10 h-full min-h-0"
    >
      <div class="space-apps-debug-chat__surface h-full min-h-0 flex flex-col overflow-hidden">
        <!-- 路由决策信息 -->
        <div
          v-if="props.adminMode && (routingDecision || orchestratorReject)"
          class="shrink-0 px-6 pt-4"
        >
          <RoutingDecisionCard
            :decision="routingDecision"
            :reject="orchestratorReject"
          />
        </div>
        <div
          v-if="getDebugConversationMessagesWithPageLoading && messages.length === 0"
          class="flex-1 min-h-0 px-6 pt-6"
        >
          <chat-conversation-skeleton :pair-count="6" />
        </div>
        <!-- 历史对话列表 -->
        <div v-else-if="messages.length > 0" class="flex-1 min-h-0 flex flex-col px-6">
          <dynamic-scroller
            ref="scroller"
            :items="messages.slice().reverse()"
            :min-item-size="CHAT_MESSAGE_MIN_ITEM_SIZE"
            key-field="render_id"
            @scroll="handleScroll"
            @wheel.passive="handleScrollerWheel"
            class="flex-1 min-h-0 overflow-y-auto scrollbar-w-none"
          >
            <template v-slot="{ item, active }">
              <dynamic-scroller-item
                :key="item.render_id"
                :item="item"
                :active="active"
                :data-index="item.id"
                :size-dependencies="
                  buildChatMessageSizeDependencies(
                    item,
                    item.id === message_id && debugChatLoading,
                  )
                "
              >
                <div class="flex flex-col gap-6 py-6">
                  <human-message
                    data-scroll-item
                    :query="item.query"
                    :image_urls="item.image_urls"
                    :account="accountStore.account"
                  />
                  <ai-message
                    :message_id="item.id"
                    :enable_text_to_speech="props.text_to_speech.enable"
                    :agent_thoughts="item.agent_thoughts"
                    :answer="item.answer"
                    :answer_parts="item.answer_parts || []"
                    :artifacts="item.artifacts || []"
                    :app="props.app"
                    :suggested_questions="
                      item.suggested_questions && item.suggested_questions.length > 0
                        ? item.suggested_questions
                        : item.id === message_id
                          ? suggested_questions
                          : []
                    "
                     :loading="
                      (item.id === message_id && debugChatLoading) ||
                      (Boolean(externalRunStream.attachedMessageId.value) &&
                        item.id === externalRunStream.attachedMessageId.value)
                    "
                    :latency="item.latency"
                    :total_token_count="item.total_token_count"
                    :show_technical_details="props.adminMode"
                    :agent_thought_default_visible="false"
                    :agent_thought_follow_latest="false"
                    @select-suggested-question="handleSubmitQuestion"
                  />
                </div>
              </dynamic-scroller-item>
            </template>
          </dynamic-scroller>
        </div>
        <!-- 对话列表为空时展示的对话开场白 -->
        <div
          v-else
          class="flex-1 min-h-0 flex flex-col p-6 gap-2 items-center justify-center overflow-y-auto scrollbar-w-none"
        >
          <!-- 应用图标与名称 -->
          <div class="flex flex-col items-center gap-2">
            <a-avatar :size="48" shape="square" class="rounded-lg" :image-url="props.app?.icon" />
            <div class="text-lg text-text-2">{{ props.app?.name }}</div>
          </div>
          <!-- 对话开场白 -->
          <div
            v-if="props.opening_statement"
            class="bg-surface-2 w-full px-4 py-3 rounded-lg text-text-2"
          >
            {{ props.opening_statement }}
          </div>
          <!-- 开场白建议问题 -->
          <div class="flex flex-col items-start gap-2 w-full">
            <div
              v-for="(opening_question, idx) in props.opening_questions.filter(
                (item) => item.trim() !== '',
              )"
              :key="idx"
              class="w-fit max-w-full px-4 py-1.5 border border-border-c rounded-lg text-text-2 cursor-pointer hover:bg-brand-soft hover:text-brand-text break-words"
              @click="async () => await handleSubmitQuestion(opening_question)"
            >
              {{ opening_question }}
            </div>
          </div>
        </div>
        <!-- 对话输入框 -->
        <div class="w-full flex flex-col shrink-0">
          <div
            v-if="clarifyPrompt"
            class="w-full max-w-[600px] mx-auto px-6 pb-2 flex justify-center"
          >
            <ChatClarifyCard
              :prompt="clarifyPrompt"
              @select="handleSelectClarify"
              @custom="handleCustomClarify"
            />
          </div>
          <div
            v-if="toolConfirmationPrompt"
            class="w-full max-w-[600px] mx-auto px-6 pb-2 flex justify-center"
          >
          <ToolConfirmationCard
            :prompt="toolConfirmationPrompt"
            @confirm="handleConfirmTool"
            @cancel="handleCancelTool"
            @dismiss="handleDismissToolConfirmation"
          />
          </div>
          <!-- 调试执行账号：仅平台级 App 需要（无归属账号，不指定后端直接拒绝） -->
          <div
            v-if="isPlatformApp"
            class="px-6 pb-2 flex items-center gap-2 text-xs text-muted"
          >
            <span class="shrink-0">{{ t('admin.apps.debugAccount.label') }}</span>
            <a-select
              v-model="debugAccountId"
              :options="debugAccountOptions"
              size="mini"
              allow-search
              :placeholder="t('admin.apps.debugAccount.placeholder')"
              class="w-[260px]"
            />
          </div>
          <!-- 顶部输入框 -->
          <div class="px-6">
            <chat-composer
              v-model="query"
              :draft-key="`admin-debug:${props.app?.id || 'new'}`"
              size="compact"
              :textarea-ref-setter="setQueryTextareaRef"
              :file-input-ref-setter="setFileInputRef"
              :image-urls="image_urls"
              :audio-urls="audio_urls"
              :audio-upload-loading="audioUploadFileLoading"
              :video-urls="video_urls"
              :video-upload-loading="videoUploadFileLoading"
              :document-names="documentNames"
              :show-image-previews="true"
              :show-upload-button="true"
              :clear-disabled="deleteDebugConversationLoading || messages.length === 0"
              :clear-loading="deleteDebugConversationLoading"
              :upload-loading="uploadFileLoading"
              :submit-loading="debugChatLoading"
              :streaming="debugChatLoading"
              :audio-to-text-loading="audioToTextLoading"
              :is-recording="isRecording"
              :allow-submit-while-streaming="true"
              :queued-messages="chatQueueItems"
              :queue-paused="chatQueuePaused"
              :queue-claiming="chatQueueClaiming"
              :queue-active="Boolean(chatQueueActiveRunId)"
              :queued-active-query="chatQueueActiveQuery"
              :clear-title="t('appStudio.debug.clearSession')"
              :placeholder="t('appStudio.debug.placeholder')"
              @clear="handleClearConversation"
              @remove-queued="chatQueue.remove"
              @resume-queue="chatQueue.resume"
              @upload="triggerFileInput"
              @file-change="handleAttachmentChange"
              @input="() => adjustQueryTextareaHeight()"
              @keydown="(event) => handleQueryKeydown(event)"
              @remove-image="
                (index) => {
                  image_urls.splice(index, 1)
                }
              "
              @remove-audio="
                (index) => {
                  audio_urls.splice(index, 1)
                }
              "
              @remove-video="
                (index) => {
                  video_urls.splice(index, 1)
                }
              "
              @remove-document="
                (index) => {
                  documentKeys.splice(index, 1)
                  documentNames.splice(index, 1)
                }
              "
              @start-record="handleStartRecord"
              @stop-record="handleStopRecord"
              @stop="() => handleStop()"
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
            {{ t('chat.messages.aiGeneratedDisclaimer') }}
          </div>
        </div>
        <!-- 停止会话按钮 -->
      </div>
    </scroll-navigator>
  </div>
</template>

<style scoped>
.space-apps-debug-chat {
  background:
    radial-gradient(circle at top left, var(--aicss-accent-soft), transparent 32%),
    radial-gradient(circle at 82% 12%, rgba(255, 158, 197, 0.28), transparent 26%),
    linear-gradient(180deg, var(--aicss-surface) 0%, var(--aicss-surface-2) 100%);
}

.space-apps-debug-chat__ambient {
  opacity: 0.9;
}

.space-apps-debug-chat__veil {
  background: var(--aicss-bg-subtle);
}

.space-apps-debug-chat__surface {
  backdrop-filter: blur(14px) saturate(1.06);
  -webkit-backdrop-filter: blur(14px) saturate(1.06);
}

:deep(.space-apps-debug-chat .glass-suggestion-bubble) {
  background: linear-gradient(135deg, rgba(255, 250, 252, 0.72) 0%, rgba(255, 240, 246, 0.58) 100%) !important;
  border-color: rgba(255, 250, 252, 0.84) !important;
  box-shadow:
    0 8px 24px rgba(233, 30, 99, 0.06),
    inset 0 1px 0 rgba(255, 250, 252, 0.9),
    inset 0 -1px 0 rgba(255, 250, 252, 0.32) !important;
  backdrop-filter: blur(16px) saturate(1.04) !important;
  -webkit-backdrop-filter: blur(16px) saturate(1.04) !important;
}

:deep(.space-apps-debug-chat .glass-suggestion-bubble:hover) {
  background: linear-gradient(135deg, rgba(255, 250, 252, 0.86) 0%, rgba(255, 240, 246, 0.7) 100%) !important;
  border-color: rgba(255, 250, 252, 0.94) !important;
}

:deep(.space-apps-debug-chat .deep-agent-timeline) {
  background: rgba(255, 250, 252, 0.98) !important;
  border-color: rgba(238, 185, 205, 0.96) !important;
  box-shadow: 0 10px 24px rgba(233, 30, 99, 0.06) !important;
}

:deep(.space-apps-debug-chat .deep-agent-step__dot),
:deep(.space-apps-debug-chat .deep-agent-todo__dot) {
  box-shadow: 0 0 0 4px rgba(255, 250, 252, 0.95) !important;
}

:deep(.space-apps-debug-chat .deep-agent-todo-list) {
  background: rgba(255, 250, 252, 0.7) !important;
  border-color: rgba(238, 185, 205, 0.9) !important;
}

:deep(.space-apps-debug-chat .deep-agent-artifact) {
  background: rgba(255, 250, 252, 0.9) !important;
  border-color: rgba(233, 30, 99, 0.18) !important;
  box-shadow: 0 8px 24px rgba(233, 30, 99, 0.06) !important;
}

:deep(.space-apps-debug-chat .deep-agent-step__technical pre) {
  background: rgba(253, 242, 246, 0.86) !important;
}

:deep(.space-apps-debug-chat .message-artifact-card) {
  background: linear-gradient(180deg, rgba(255, 250, 252, 0.92), rgba(253, 242, 246, 0.86)) !important;
  border-color: rgba(238, 185, 205, 0.95) !important;
  box-shadow: 0 10px 28px rgba(233, 30, 99, 0.06) !important;
}
</style>
