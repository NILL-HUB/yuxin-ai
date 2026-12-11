<script setup lang="ts">
import AiDynamicBackground from '@/shared/components/AiDynamicBackground.vue'
import SiteFilingFooter from '@/shared/components/SiteFilingFooter.vue'
import AiMessage from '@/shared/components/AiMessage.vue'
import BillingUsageIndicator from '@/user/components/BillingUsageIndicator.vue'
import ChatComposer from '@/shared/components/ChatComposer.vue'
import ChatSubmitChoiceModal from '@/shared/components/ChatSubmitChoiceModal.vue'
import ChatClarifyCard from '@/shared/components/chat/ChatClarifyCard.vue'
import ExecutionLocationChip from '@/shared/components/ExecutionLocationChip.vue'
import ToolConfirmationCard from '@/shared/components/ToolConfirmationCard.vue'
import MemoryConfirmationCard from '@/shared/components/MemoryConfirmationCard.vue'
import type { ClarifyOption, MemoryClarifyPrompt } from '@/shared/models/memory-clarify'
import RealtimeVoiceDock from '@/user/components/RealtimeVoiceDock.vue'
import RunFailureBanner from '@/user/components/RunFailureBanner.vue'
import TaskDock from '@/user/components/TaskDock.vue'
import ScheduleSuggestionCard, { type ScheduleSuggestion } from '@/user/components/ScheduleSuggestionCard.vue'
import HumanMessage from '@/shared/components/HumanMessage.vue'
import ChatConversationSkeleton from '@/shared/components/skeletons/ChatConversationSkeleton.vue'
import ChatTurnNavigator from '@/shared/components/chat/ChatTurnNavigator.vue'
import { QueueEvent, getDesktopDeviceId } from '@/shared/config'
import { useGenerateSuggestedQuestions } from '@/shared/hooks/use-ai'
import { useGetHomeIntent } from '@/user/hooks/use-home'
import { useChatAttachments } from '@/shared/hooks/use-chat-attachments'
import { useChatQueryInput } from '@/shared/hooks/use-chat-query-input'
import { getActivePinia } from 'pinia'
import { useWorkbenchComposeStore } from '@/user/stores/workbench-compose'
import { useGetConversationName } from '@/shared/hooks/use-conversation'
import {
  getConversationCredits,
  getConversationExecutionTarget,
  updateConversationExecutionTarget,
  deleteMessage,
} from '@/shared/services/conversation'
import type { ConversationExecutionTarget } from '@/shared/models/conversation'
import {
  useAssistantAgentChat,
  useGetAssistantAgentCapabilities,
  useGenerateAssistantAgentIntroduction,
  useDeleteAssistantAgentConversation,
  useGetAssistantAgentMessagesWithPage,
  useStopAssistantAgentChat,
} from '@/shared/hooks/use-assistant-agent'
import { useChatQueue } from '@/shared/hooks/use-chat-queue'
import { subscribeRealtimeSignal } from '@/shared/services/realtime-signal'
import { useExternalRunStream } from '@/shared/hooks/use-external-run-stream'
import {
  connectRunStream,
  isSyntheticFrame,
} from '@/shared/utils/run-stream'
import type { ChatQueueItem } from '@/shared/services/chat-queue'
import { useAudioToText, useAudioPlayer, waitForRef } from '@/shared/hooks/use-audio'
import {
  stopChatRun,
  forceStopChatRun,
  getChatRunStatus,
  resumeAssistantAgentChat,
} from '@/shared/services/assistant-agent'
import { probeConversationActiveRun } from '@/shared/utils/active-run'
import {
  confirmToolConfirmation,
  postToolConfirmationCancel,
} from '@/shared/services/tool-confirmation'
import {
  confirmMemoryConfirmation,
  cancelMemoryConfirmation,
} from '@/user/services/memory-confirmation'
import { getPrivacyStatus, verifyPrivacyPin } from '@/shared/services/privacy'
import { getErrorMessage } from '@/shared/utils/error'
import { setPrivacyEnabled, setPrivacyUnlock } from '@/shared/stores/privacy'
import { refreshThemeFromServer } from '@/shared/theme'
import type { MemoryConfirmationPrompt } from '@/shared/models/memory-confirmation'
import { useAccountStore } from '@/shared/stores/account'
import { useCredentialStore } from '@/shared/stores/credential'
import storage from '@/shared/utils/storage'
import { Message } from '@arco-design/web-vue'
import AudioRecorder from 'js-audio-recorder'
import {
  computed,
  nextTick,
  onMounted,
  onUnmounted,
  onActivated,
  onDeactivated,
  ref,
  watch,
} from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useGetCurrentUser } from '@/shared/hooks/use-account'
import { redirectToLogin } from '@/shared/utils/login-redirect'
import { shouldBlockSubmit } from '@/user/views/pages/home-stream-round'
import {
  HOME_NEW_CONVERSATION_QUERY_KEY,
  hasHomeNewConversationQuery,
  removeHomeNewConversationQuery,
  shouldSkipHomeConversationDelete,
  stripHomeNewConversationQuery,
} from '@/user/views/pages/home-new-conversation'
import { isCredentialLoggedIn } from '@/shared/utils/auth'
import {
  applyChatStreamEvent,
  withChatRenderId,
  type ToolConfirmationPrompt,
  type StreamMessage,
  type StreamState,
  type StreamEventResponse,
} from '@/shared/views/chat-stream'
import { promoteNewConversationWorkbench } from '@/shared/views/workbench'
import {
  estimateTokenCount,
  normalizeMessageMetrics,
  toNonNegativeNumber,
  toPositiveNumber,
  type MessageMetrics,
} from '@/shared/views/chat-metrics'
import type { HomeIntentData, HomeIntentRecommendedAgent, HomeIntentRecommendedTool } from '@/shared/models/home'
import type { BillingUsageEvent } from '@/shared/models/billing-metering'
import { calculateScrollDuration, smoothScroll } from '@/shared/utils/scrollAnimation'
import { ASSISTANT_APP } from '@/shared/config/brand'

// 定义组件名称以支持 keep-alive
defineOptions({
  name: 'HomeView',
})

// 1.定义页面所需数据
const homePageRef = ref<HTMLElement | null>(null)
const bottomAnchorRef = ref<HTMLElement | null>(null)
const image_urls = ref<string[]>([])
const audio_urls = ref<string[]>([])
const video_urls = ref<string[]>([])
// 文档附件的 upload_file key（`/upload-files/file` 返回 key 而非 URL）。
// 与 audio/video 分开存：提交时走 file_urls 字段，服务端据此解析成文本注入本轮上下文。
const document_keys = ref<string[]>([])
// 文档显示名（与 document_keys 同序，供待发列表展示；服务端会用 upload_file.name 复核）
const document_names = ref<string[]>([])
const HOME_QUERY_DRAFT_STORAGE_KEY = 'draft:home:query'
const HOME_INTRO_AUDIO_PLAYED_KEY = 'home:intro:audio:played' // localStorage key for tracking audio play status
const INPUT_BREATHE_TIMEOUT_MS = 1200
const {
  query,
  queryTextareaRef,
  adjustQueryTextareaHeight,
  restoreQueryDraft: restoreHomeQueryDraft,
} = useChatQueryInput({
  getDraftKey: () => HOME_QUERY_DRAFT_STORAGE_KEY,
  minHeight: 36,
  maxHeight: 220,
})
const fileInput = ref<HTMLInputElement | null>(null)
// 工作台已上提全局布局（WorkbenchDock）：其它页面点「让小钰改」会跳回本页，
// 指令经 compose store 交接；这里负责预填主输入框（用户确认后发送）。
// 无 Pinia 的轻量挂载（单测）下降级为无操作——与 AiMessage 的既有模式一致。
const workbenchComposeStore = getActivePinia() ? useWorkbenchComposeStore() : null
const consumeWorkbenchCompose = () => {
  const instruction = workbenchComposeStore?.consume() || ''
  if (!instruction) return
  query.value = instruction
  nextTick(() => {
    queryTextareaRef.value?.focus()
    adjustQueryTextareaHeight()
  })
}
watch(() => workbenchComposeStore?.pending, () => consumeWorkbenchCompose())
onMounted(() => consumeWorkbenchCompose())
const setQueryTextareaRef = (element: HTMLTextAreaElement | null) => {
  queryTextareaRef.value = element
}
const setFileInputRef = (element: HTMLInputElement | null) => {
  fileInput.value = element
}
/**
 * 统一附件入口：`+` 号选中的任意文件按类型分流到各自通道。
 *
 * 上传执行已收敛到 `useChatAttachments`（单一实现，桌面组件/应用内对话共用），
 * 这里只负责把结构化拒绝原因渲染成可读文案。
 */
const {
  imageUploadLoading: uploadFileLoading,
  audioUploadLoading: audioUploadFileLoading,
  videoUploadLoading: videoUploadFileLoading,
  handleFiles: uploadAttachmentFiles,
} = useChatAttachments({
  imageUrls: image_urls,
  audioUrls: audio_urls,
  videoUrls: video_urls,
  documentKeys: document_keys,
  documentNames: document_names,
  preferLocalDocuments: true,
  chunkedLargeDocuments: true,
  onUploadFailed: (file, error) => {
    Message.error(
      t('chat.composer.uploadFailedNamed', { name: file.name }) +
        '：' +
        getErrorMessage(error, ''),
    )
  },
})

const handleAttachmentFileChange = async (event: Event) => {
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
      continue
    }
    if (reason.code === 'too_many') {
      const kindLabel = t(
        `chat.composer.attachmentKind${reason.kind.charAt(0).toUpperCase()}${reason.kind.slice(1)}`,
      )
      Message.warning(
        t('chat.composer.fileCountLimit', { kind: kindLabel, limit: reason.limit }),
      )
      continue
    }
    Message.warning(
      t('chat.composer.unsupportedType', {
        extension: reason.extension || '未知',
      }),
    )
  }
}

const isRecording = ref(false) // 是否正在录音
const audioBlob = ref<Blob | null>(null) // 录音后音频的blob
type RecorderLike = {
  start: () => Promise<unknown>
  stop: () => Promise<unknown> | void
  getWAVBlob: () => Blob
}
let recorder: RecorderLike | null = null // RecordRTC实例

// 个性化介绍流式事件数据
interface IntroductionStreamData {
  content?: string
  is_first_time?: boolean
  suggested_questions_message_id?: string
  message_id?: string
  latency?: number
  total_token_count?: number
}
const task_id = ref('')
const message_id = ref('')
const scroller = ref<HTMLElement | null>(null)
const emptyStateScroller = ref<HTMLElement | null>(null)
const scrollToBottomButtonCenterX = ref<number | null>(null)
const scrollHeight = ref(0)
const shouldAutoScrollToBottom = ref(true)
const showScrollToBottomButton = ref(false)
const humanMessageElements = ref<HTMLElement[]>([])
const currentHumanMessageIndex = ref(-1)
const HUMAN_NAV_BOTTOM_DISTANCE_THRESHOLD = 500
const isStreamingResponse = ref(false)
const billingEvents = ref<BillingUsageEvent[]>([])
// 会话级累计消耗（卡片主指标；2026-10-07 产品要求）：每轮 billing_final 的
// delta_credits 累加，新建/切换会话时归零。按 message_id 去重，避免流式多次
// 更新状态时重复计数。单条消息的消耗由消息项展示（见 ai-message 的 credits）。
const sessionCredits = ref(0)
const countedRoundMessageIds = new Set<string>()
const accumulateSessionCredits = (roundMessageId: string) => {
  if (!roundMessageId || countedRoundMessageIds.has(roundMessageId)) return
  const final = billingEvents.value.filter((e) => e.event === 'billing_final').pop()
  if (!final) return
  countedRoundMessageIds.add(roundMessageId)
  sessionCredits.value += Number(final.delta_credits ?? final.total_credits ?? 0)
}
const resetSessionCredits = () => {
  countedRoundMessageIds.clear()
  sessionCredits.value = 0
  messageCreditsById.value = {}
}
// 服务端回显：每条消息的实扣额（键=message_id）与会话累计基数。
// 实时流只带「本轮」消耗，历史会话必须靠服务端回填，否则刷新后
// 「本次消耗 / 会话累计消耗」全部消失（2026-10-08 反馈）。
const messageCreditsById = ref<Record<string, number>>({})
const loadConversationCredits = async (conversationId: string) => {
  if (!conversationId) {
    resetSessionCredits()
    return
  }
  try {
    const resp = await getConversationCredits(conversationId)
    messageCreditsById.value = resp.data?.message_credits || {}
    // 以服务端口径为基数，实时累计在此基础上叠加（避免估算与实扣漂移）
    sessionCredits.value = Number(resp.data?.total_credits || 0)
    countedRoundMessageIds.clear()
  } catch (error) {
    // 回显失败不影响聊天：实时链路仍会展示本轮消耗
    console.error('Failed to load conversation credits:', error)
  }
}
// 单条消息展示的消耗：服务端值优先，其次（最新一条）用实时值
const resolveMessageCredits = (item: { id?: string }) => {
  const persisted = messageCreditsById.value[String(item.id || '')]
  if (typeof persisted === 'number') return persisted
  return item.id === messages.value[0]?.id ? currentRoundCredits.value : -1
}
// 本轮（最新一轮）的消耗：用于给最新消息展示「本次消耗」
const currentRoundCredits = computed(() => {
  const final = billingEvents.value.filter((e) => e.event === 'billing_final').pop()
  return final ? Number(final.delta_credits ?? final.total_credits ?? 0) : -1
})
const toolConfirmationPrompt = ref<ToolConfirmationPrompt | null>(null)
const memoryConfirmationPrompt = ref<MemoryConfirmationPrompt | null>(null)
// 模糊提问澄清（后端 memory_clarify_required）：A/B 候选 + 自定义入口
const clarifyPrompt = ref<MemoryClarifyPrompt | null>(null)
const memoryConfirmationLoading = ref(false)
const memoryPrivacyEnabled = ref(false)

const loadMemoryPrivacyStatus = async () => {
  try {
    const status = await getPrivacyStatus()
    memoryPrivacyEnabled.value = Boolean(status.enabled)
    setPrivacyEnabled(Boolean(status.enabled))
  } catch {
    memoryPrivacyEnabled.value = false
  }
}
// 最近一次用户提问（文本 + 图片）：确认读取机密记忆后自动重发上一问时复用既有发送链路
const lastUserMessage = ref<{ query: string; image_urls: string[] } | null>(null)
const scheduleSuggestion = ref<ScheduleSuggestion | null>(null)
// 流式轮次标识：只有「当前展示的轮次」可以写 UI。
// 用户切换/新建会话时旧轮次可能仍在后台收尾（stop 是异步的），它的 SSE 事件不得再
// 写入新会话的界面；后端仍会照常执行与落库，切回旧会话时从历史恢复。
let streamRequestSequence = 0
// 用户提交序号：每次真正提交新问题 +1。
// 「新建会话」的清理是异步的（停止旧轮次/删除空会话，可能数秒），若期间用户已经
// 发出新消息，说明出现更新的用户意图，旧的新建流程必须放弃后续清空动作——
// 否则会把刚发出的消息/会话一起清掉（2026-11-22 浏览器实测：发送后约 5s 界面
// 回到欢迎态，任务卡永远显示「正在思考」）。
let userSubmitSequence = 0
// 语音轮次占用的标识（与文本轮次共用同一 activeStreamRequestId 命名空间）
let voiceStreamRequestId = 0
const activeStreamRequestId = ref(0)
// 活跃轮次所属会话：用于「能否发送」的判定——同一会话内禁止并发，切到别的会话可发
const activeStreamConversationId = ref('')
// 当前轮次的 SSE 中止器：仅作为网络异常/超时兜底断开订阅。
// 对话已任务化，abort 不会停止 Celery 里的执行；停止必须走 run stop（或旧
// stop 接口）让后端停止标记生效。提前 abort 只会让前端抢在后端落库前重拉
// 历史，把已经流式展示的内容替换成空白。
let activeStreamAbortController: AbortController | null = null
// 任务化对话的 run_id（由 run 引导帧携带）：停止时优先按 run 取消并等待终态。
let activeRunId = ''
// 已发出停止、正在等待后端收口：按钮显示「正在停止…」并禁止重复发送
const stopRequestPending = ref(false)
// 本轮失败/超时的可读原因：非空时显示「继续执行」提示条（用户主动停止不显示）
const runFailureHint = ref('')
// 仅当「当前会话」有活跃轮次时，输入区才进入停止/禁用态。
// 其他会话仍在后台收尾时不能把新会话的发送按钮变成停止（实测会把新消息吞掉）。
const isCurrentConversationStreaming = computed(
  () =>
    (assistantAgentChatLoading.value &&
      activeStreamConversationId.value === selectedConversationId.value) ||
    // 服务端派发/外部 run：本端没有自己的流，但当前会话确实在执行
    Boolean(chatQueueActiveRunId.value),
)
// 失败 run 的断点续跑令牌（仅存在 pending checkpoint 时由后端下发）
const runResumeToken = ref<Record<string, string> | null>(null)
const runFailureRunId = ref('')
const route = useRoute()
const router = useRouter()
const { t, locale } = useI18n()
const isHomeRoute = computed(() => route.path === '/home')
const introductionAbortController = ref<AbortController | null>(null)
const accountStore = useAccountStore()
const credentialStore = useCredentialStore()

// 执行位置：云端 / 指定设备。会话 `desktop_device_id` 是后端唯一事实源；
// 前端只做展示与切换，Web 默认云端，桌面客户端默认本机。
const initialRouteDeviceId =
  typeof route.query.device_id === 'string' ? route.query.device_id.trim() : ''
const initialHasConversation = String(route.query.conversation_id || '').trim() !== ''
const initialDesktopDeviceId = initialHasConversation ? '' : getDesktopDeviceId()
const executionScope = ref<'cloud' | 'device'>(
  initialRouteDeviceId || initialDesktopDeviceId ? 'device' : 'cloud',
)
const executionDeviceId = ref(initialRouteDeviceId || initialDesktopDeviceId || '')
// 只有用户主动切换后才覆盖请求里的 device_id；未切换时保持“缺省=不改动”，
// 避免打开历史会话时抢在后端返回前误把设备绑定清空。
const executionDeviceIdOverride = ref<string | undefined>(undefined)
const { current_user, loadCurrentUser } = useGetCurrentUser()
const selectedConversationId = ref(String(route.query.conversation_id || '').trim())
const isHandlingNewConversationRequest = ref(false)
const hasCompletedInitialHomeLoad = ref(false)
const isAuthenticated = computed(() => isCredentialLoggedIn(credentialStore.credential))
const userDisplayName = computed(() => {
  return (accountStore.account?.name || '').trim() || t('home.greetingFallback')
})
const defaultOpeningQuestions = computed(() => [
  t('home.defaultIntroduction.tryQuestion1'),
  t('home.defaultIntroduction.tryQuestion2'),
  t('home.defaultIntroduction.tryQuestion3'),
])
const HOME_INTRO_AUDIO_STREAM_ID = 'home-introduction-audio'
const opening_questions = ref<string[]>([...defaultOpeningQuestions.value])
const homeIntentRequestVersion = ref(0)
const homeIntentApplied = ref(false)
const recommendedAgents = ref<HomeIntentRecommendedAgent[]>([])
const recommendedTools = ref<HomeIntentRecommendedTool[]>([])
const introductionLatency = ref(0)
const introductionTotalTokenCount = ref(0)
// 从 localStorage 恢复播放状态，防止刷新后重复播放
const hasIntroductionAutoPlayed = ref(storage.get(HOME_INTRO_AUDIO_PLAYED_KEY, false))
const defaultAssistantIntroduction = computed(() => {
  // 建议问题只由 AiMessage 下方的可点击按钮渲染（opening_questions）；
  // 开场白正文不再重复列一遍同样的三条问题（2026-11-13 实测：先列表后按钮重复展示）。
  return [
    `### Hi，${userDisplayName.value}`,
    '',
    t('home.defaultIntroduction.welcome'),
    '',
    `- ${t('home.defaultIntroduction.capability1')}`,
    `- ${t('home.defaultIntroduction.capability2')}`,
    `- ${t('home.defaultIntroduction.capability3')}`,
  ].join('\n')
})
const assistantIntroduction = ref('')
const { stopAudioStream, isPlaying: _isPlaying } = useAudioPlayer()
const voiceMode = ref(false)
const voiceStreaming = ref(false)
const voiceMessageStarted = ref(false)
const voiceStreamState = ref<StreamState | null>(null)
const { loadHomeIntent } = useGetHomeIntent()
const { suggested_questions, handleGenerateSuggestedQuestions } = useGenerateSuggestedQuestions()
const {
  loading: generateAssistantAgentIntroductionLoading,
  handleGenerateAssistantAgentIntroduction,
} = useGenerateAssistantAgentIntroduction()
const {
  capabilities: assistantAgentCapabilities,
  loadAssistantAgentCapabilities,
} = useGetAssistantAgentCapabilities()
const { loading: assistantAgentChatLoading, handleAssistantAgentChat } = useAssistantAgentChat()
const { handleStopAssistantAgentChat } = useStopAssistantAgentChat()

// 对话排队（服务端队列）：运行中插话 → 选择「立即发送（打断）/ 排队等待」；
// 当前轮结束后由本端认领并自动发送下一条。队列跨设备共享（手机可管理电脑排的队）。
const roundStoppedByUser = ref(false)
const chatQueue = useChatQueue({
  scope: 'home',
  // 小钰是 run 化入口：下一条由服务端派发，本端不再认领（避免多端各发一次）。
  enableClientDispatch: false,
  getConversationId: () => selectedConversationId.value,
  isRunning: () =>
    assistantAgentChatLoading.value &&
    activeStreamConversationId.value === selectedConversationId.value,
  sendQueued: (item) => sendQueuedMessage(item),
  onError: (message) => Message.warning(message),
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
let offRealtimeSignal: (() => void) | null = null
let offWake: (() => void) | null = null
const {
  loading: getAssistantAgentMessagesWithPageLoading,
  messages,
  loadAssistantAgentMessages,
} = useGetAssistantAgentMessagesWithPage()
const {
  loading: getConversationNameLoading,
  name: currentConversationName,
  loadConversationName,
} = useGetConversationName()
const {
  loading: deleteAssistantAgentConversationLoading,
  handleDeleteAssistantAgentConversation, //
} = useDeleteAssistantAgentConversation()
const { loading: audioToTextLoading, text, handleAudioToText } = useAudioToText()
const typingBreathing = ref(false)
let inputBreathTimer: number | null = null
const clearInputBreathTimer = () => {
  if (typeof window === 'undefined') return
  if (inputBreathTimer === null) return
  window.clearTimeout(inputBreathTimer)
  inputBreathTimer = null
}
const triggerTypingBreathing = () => {
  if (typeof window === 'undefined') return
  typingBreathing.value = true
  clearInputBreathTimer()
  inputBreathTimer = window.setTimeout(() => {
    typingBreathing.value = false
    inputBreathTimer = null
  }, INPUT_BREATHE_TIMEOUT_MS)
}
const isInputBreathing = computed(() => {
  return typingBreathing.value || isRecording.value || audioToTextLoading.value
})
const canAssistantImageInput = computed(() => {
  return assistantAgentCapabilities.value?.image_input?.enabled === true
})

const normalizeConversationId = (value: unknown) => String(value || '').trim()

const loadSelectedConversationName = async (conversation_id: string = selectedConversationId.value) => {
  const normalizedConversationId = normalizeConversationId(conversation_id)
  if (!normalizedConversationId) {
    currentConversationName.value = ''
    return
  }

  try {
    await loadConversationName(normalizedConversationId)
  } catch {
    currentConversationName.value = ''
  }
}

const emitRecentConversationsRefresh = () => {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new CustomEvent('recent-conversations:refresh'))
}

const syncRouteConversationId = async (conversation_id: string) => {
  const normalizedConversationId = normalizeConversationId(conversation_id)
  const currentConversationId = normalizeConversationId(route.query.conversation_id)
  if (normalizedConversationId === currentConversationId) return

  // 首轮请求创建会话：把新会话临时作用域里已打开的工作台内容迁移到真实会话 id。
  // 必须在 router.replace 之前调用（路由 watch 会在切换后丢弃临时作用域）。
  if (!currentConversationId && normalizedConversationId) {
    promoteNewConversationWorkbench(normalizedConversationId)
  }

  const query = { ...route.query }
  if (normalizedConversationId) {
    query.conversation_id = normalizedConversationId
  } else {
    delete query.conversation_id
  }

  await router.replace({ path: '/home', query })
}

const normalizeAllMessageMetrics = () => {
  messages.value.forEach((message) => normalizeMessageMetrics(message as MessageMetrics))
}

const reloadAssistantMessages = async (
  init: boolean,
  conversation_id: string = selectedConversationId.value,
) => {
  // 停止/收尾竞态保护：worker 可能尚未落库，init 重载拿到空列表时如果直接覆盖，
  // 用户刚看到的对话会瞬间变成首页欢迎态（2026-11-25 前端 QC 长回答停止复现）。
  // 这里保留当前已展示内容并延迟重试一次，等落库完成再刷新。
  const previous = init ? [...messages.value] : []
  await loadAssistantAgentMessages(init, conversation_id)
  if (init && conversation_id && previous.length > 0 && messages.value.length === 0) {
    messages.value = previous
    window.setTimeout(() => {
      if (selectedConversationId.value === conversation_id) {
        void loadAssistantAgentMessages(true, conversation_id)
      }
    }, 3000)
    return
  }
  normalizeAllMessageMetrics()
  // 历史会话的算力回显（每条消息 + 会话累计）
  await loadConversationCredits(conversation_id)
}

const applyExecutionTarget = (target: ConversationExecutionTarget) => {
  executionScope.value = target.scope === 'device' ? 'device' : 'cloud'
  executionDeviceId.value = String(target.device_id || '')
}

/** 新会话/无会话：按 URL 选择 > 桌面本机 > 云端 初始化。 */
const resetExecutionLocation = () => {
  const routeDeviceId =
    typeof route.query.device_id === 'string' ? route.query.device_id.trim() : ''
  const desktopDeviceId = getDesktopDeviceId()
  executionDeviceIdOverride.value = undefined
  executionScope.value = routeDeviceId || desktopDeviceId ? 'device' : 'cloud'
  executionDeviceId.value = routeDeviceId || desktopDeviceId || ''
}

/** 打开历史会话：以服务端 `desktop_device_id` 为准，避免 UI 猜错位置。 */
const loadExecutionLocation = async (conversationId: string) => {
  if (!conversationId) {
    resetExecutionLocation()
    return
  }
  executionDeviceIdOverride.value = undefined
  try {
    const resp = await getConversationExecutionTarget(conversationId)
    applyExecutionTarget(resp.data)
    // 历史会话以服务端绑定为准：即使桌面客户端默认本机，也不要在续聊云端
    // 会话时静默把它改成设备；显式空串用于阻止 hook 回退到本机 device id。
    executionDeviceIdOverride.value =
      resp.data.scope === 'device' ? resp.data.device_id : ''
  } catch {
    // 读取失败保留当前展示；下一次进入会话会重试
  }
}

const handleExecutionLocationSelect = async (payload: {
  scope: 'cloud' | 'device'
  deviceId: string
}) => {
  if (assistantAgentChatLoading.value) {
    Message.warning(t('home.execution.streamingDisabled'))
    return
  }
  const previous = {
    scope: executionScope.value,
    deviceId: executionDeviceId.value,
  }
  const nextScope = payload.scope === 'device' ? 'device' : 'cloud'
  const nextDeviceId = nextScope === 'device' ? String(payload.deviceId || '') : ''
  if (nextScope === 'device' && !nextDeviceId) return

  executionScope.value = nextScope
  executionDeviceId.value = nextDeviceId
  executionDeviceIdOverride.value = nextDeviceId

  // URL 只保留当前选择，避免设备页带来的旧 device_id 在刷新/抢跑时重新绑定。
  const nextQuery = { ...route.query }
  if (nextScope === 'device') {
    nextQuery.device_id = nextDeviceId
  } else {
    delete nextQuery.device_id
  }
  if (String(nextQuery.device_id || '') !== String(route.query.device_id || '')) {
    void router.replace({ path: route.path, query: nextQuery })
  }

  // 新会话尚未落库：选择先留在本地，第一条消息携带 device_id 完成绑定。
  if (!selectedConversationId.value) return

  try {
    const resp = await updateConversationExecutionTarget(selectedConversationId.value, {
      scope: nextScope,
      device_id: nextDeviceId,
    })
    applyExecutionTarget(resp.data)
    executionDeviceIdOverride.value =
      resp.data.scope === 'device' ? resp.data.device_id : ''
    Message.success(t('home.execution.updateSuccess'))
  } catch {
    executionScope.value = previous.scope
    executionDeviceId.value = previous.deviceId
    executionDeviceIdOverride.value = undefined
    Message.error(t('home.execution.updateFailed'))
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

const handleQueryInput = () => {
  triggerTypingBreathing()
  adjustQueryTextareaHeight()
}

const truncateHumanNavPreview = (text: string, maxLength: number = 320) => {
  const normalizedText = String(text || '').trim()
  const characters = Array.from(normalizedText)
  if (characters.length <= maxLength) return normalizedText
  return `${characters.slice(0, maxLength).join('')}...`
}

const streamingAnswer = computed(() => String(messages.value[0]?.answer || ''))
// 评价卡片只保留最新一条（消息可能没有 id，用 render_id/created_at 兜底）
const feedbackKeyOf = (item: any) =>
  String(item?.render_id || item?.id || item?.created_at || '')
const latestFeedbackKey = computed(() => {
  const first = messages.value[0]
  if (!first || !first.answer) return ''
  return feedbackKeyOf(first)
})
const humanNavItems = computed(() => {
  return messages.value
    .slice()
    .reverse()
    .map((item, index) => {
      const query = String(item.query || '').trim()
      const answer = String(item.answer || '').trim()
      const imageCount = Array.isArray(item.image_urls) ? item.image_urls.length : 0

      return {
        key: item.id || `${item.created_at}-${index}`,
        previewText: truncateHumanNavPreview(
          query ||
            (imageCount > 0
              ? t('home.messages.imageCount', { count: imageCount })
              : t('home.messages.empty')),
        ),
        assistantPreview: answer ? truncateHumanNavPreview(answer) : '',
      }
    })
})

watch(streamingAnswer, () => {
  if (!isStreamingResponse.value || !shouldAutoScrollToBottom.value) return
  nextTick(() => {
    if (!isStreamingResponse.value || !shouldAutoScrollToBottom.value) return
    scrollChatToBottom()
  })
})

const resetAssistantIntroduction = () => {
  assistantIntroduction.value = defaultAssistantIntroduction.value
}

const resetAssistantIntroductionMetrics = () => {
  introductionLatency.value = 0
  introductionTotalTokenCount.value = 0
  hasIntroductionAutoPlayed.value = false
  storage.remove(HOME_INTRO_AUDIO_PLAYED_KEY) // 清除 localStorage 中的播放状态
}

const normalizeIntroductionMetrics = (
  requestDurationMs: number = 0,
  fallbackContent: string = '',
) => {
  const normalizedLatency = requestDurationMs > 0 ? requestDurationMs / 1000 : 0
  const normalizedContent = String(fallbackContent || assistantIntroduction.value || '').trim()

  if (introductionLatency.value <= 0) {
    introductionLatency.value = Number(normalizedLatency.toFixed(2))
  }

  if (introductionTotalTokenCount.value <= 0) {
    introductionTotalTokenCount.value = normalizedContent
      ? estimateTokenCount(normalizedContent)
      : 0
  }
}

const resetOpeningQuestions = () => {
  opening_questions.value = [...defaultOpeningQuestions.value]
}

const buildIntentIntroduction = (intentData: HomeIntentData) => {
  const intent = String(intentData.intent || '').trim()
  // 不向用户展示模型置信度：百分比会被当成真实概率，制造虚假精度；
  // 低置信时后端已回退默认开场白，这里只保留意图句与操作。
  const sections = [
    `### Hi，${userDisplayName.value}`,
    '',
    t('home.intent.title'),
    '',
    `- ${intent || t('home.intent.fallback')}`,
    '',
    `**${t('home.intent.cta')}**`,
  ]
  const resumeQuestion = String(intentData.resume_question || '').trim()
  if (intentData.should_ask_continue && resumeQuestion) {
    sections.splice(3, 0, `> ${resumeQuestion}`)
  }
  return sections.join('\n')
}

const applyHomeIntentResult = (intentData: HomeIntentData): boolean => {
  // 新账号/无历史时后端返回 is_default 的占位意图（置信度 0%），
  // 不能当成「基于你最近的对话识别的意图」展示；回退到默认开场白。
  if (intentData.is_default && !intentData.should_ask_continue) {
    return false
  }
  assistantIntroduction.value = buildIntentIntroduction(intentData)
  const intentActions = Array.isArray(intentData.suggested_actions)
    ? intentData.suggested_actions
        .map((item) => String(item?.label || '').trim())
        .filter((item) => item !== '')
    : []
  let actions = intentActions
  if (intentData.should_ask_continue) {
    const resumeAction = intentActions.find((label) => label.includes(t('home.intent.resumeTaskLabel')))
    actions = [
      resumeAction || t('home.intent.resumeTaskLabel'),
      t('home.intent.startNewTaskLabel'),
      ...intentActions.filter(
        (label) => label !== resumeAction && label !== t('home.intent.startNewTaskLabel'),
      ),
    ]
  }
  opening_questions.value = [...new Set(actions)].slice(0, 3)
  if (opening_questions.value.length === 0) {
    opening_questions.value = [...defaultOpeningQuestions.value]
  }
  recommendedAgents.value = Array.isArray(intentData.recommended_agents)
    ? intentData.recommended_agents.filter((item) => String(item?.name || '').trim() !== '')
    : []
  recommendedTools.value = Array.isArray(intentData.recommended_tools)
    ? intentData.recommended_tools.filter((item) => String(item?.name || '').trim() !== '')
    : []
  introductionLatency.value = 0
  introductionTotalTokenCount.value = estimateTokenCount(assistantIntroduction.value)
  homeIntentApplied.value = true
  return true
}

const tryLoadHomeIntent = async () => {
  if (!isHomeRoute.value || !isAuthenticated.value) return false

  const requestVersion = ++homeIntentRequestVersion.value
  try {
    const intentData = await loadHomeIntent()
    if (requestVersion !== homeIntentRequestVersion.value) return false
    return applyHomeIntentResult(intentData)
  } catch {
    return false
  }
}

const handleShowLoginModal = () => {
  redirectToLogin()
}

const ensureLogin = () => {
  if (isAuthenticated.value) return true
  handleShowLoginModal()
  return false
}

const initializeHomeAfterLogin = async () => {
  if (hasHomeNewConversationQuery(route.query)) return

  await loadCurrentUser()
  if (current_user.value && Object.keys(current_user.value).length > 0) {
    accountStore.update(current_user.value)
    // onMounted 时账号还没加载，默认开场介绍会缓存成「Hi，朋友」的问候；
    // 姓名就绪后刷新一次，避免「标题叫我真名、介绍叫我朋友」的不一致
    // （2026-11-20 非技术用户真机走查发现）。
    if (!homeIntentApplied.value && messages.value.length === 0) {
      resetAssistantIntroduction()
    }
  }
  try {
    await loadAssistantAgentCapabilities()
  } catch {
    // 能力接口失败时保持默认文本模式，不阻塞新建会话加载。
  }

  // 初始化是异步的：期间用户可能已经输入并发送了消息（已创建会话、messages 非空）。
  // 此时不能再按「空会话」清空 messages，否则刚发出的对话视图会被吞掉，页面退回
  // 意图卡/开场白（实测：/home 发送图片任务后界面仍停在首页，会话在后台跑）。
  if (activeStreamRequestId.value !== 0 || messages.value.length > 0) {
    return
  }

  // 主页已由新建会话承担：未指定 conversation_id 时只展示开场白，
  // 只有从最近对话进入时才恢复对应会话的消息。
  try {
    if (selectedConversationId.value) {
      await reloadAssistantMessages(true, selectedConversationId.value)
      await externalRunStream.refreshProbe()
      await loadSelectedConversationName(selectedConversationId.value)
      await loadExecutionLocation(selectedConversationId.value)
    } else {
      messages.value = []
      resetSessionCredits()
      currentConversationName.value = ''
      resetExecutionLocation()
      await loadSelectedConversationName('')
    }
  } catch (error) {
    console.error('Failed to load initial messages:', error)
  }

  if (isHomeRoute.value) {
    await loadAssistantIntroduction()
  }
}

watch(isAuthenticated, (loggedIn) => {
  if (loggedIn) {
    chatQueue.startPolling()
    return
  }
  chatQueue.stopPolling()
  accountStore.clear()
  messages.value = []
  resetSessionCredits()
  task_id.value = ''
  message_id.value = ''
  currentConversationName.value = ''
  shouldAutoScrollToBottom.value = true
})

watch(
  () => route.query.conversation_id,
  async (newValue, oldValue) => {
    const normalizedConversationId = normalizeConversationId(newValue)
    const oldConversationId = normalizeConversationId(oldValue)
    if (normalizedConversationId === oldConversationId) return

    // 空的 conversation_id 不代表「切换到别的会话」——清理 new_conversation 查询参数等
    // 路由变化会把它删掉。直接忽略，避免误判为切走而放弃正在展示的轮次。
    // 历史缺陷（2026-10-09 浏览器实测）：流中该参数被清空 → watcher 放弃本轮 →
    // 后续 45 条正文事件全被轮次隔离拦掉，界面整段空白（后端落库却完整）。
    if (!normalizedConversationId) return

    selectedConversationId.value = normalizedConversationId
    // 首轮由服务端创建会话后，本组件会 syncRouteConversationId 把 conversation_id 写回路由，
    // 从而**再次触发本 watcher**。此时活跃轮次就属于这个会话，不能当作「切走」处理：
    // 历史缺陷（2026-10-09 浏览器实测）：无条件 abandonActiveStream() 会把本轮自己放弃，
    // 之后所有 SSE 事件被轮次隔离拦掉 → 审批卡片不弹、正文不出、进度消失。
    const isOwnRoundRouteSync = (
      activeStreamRequestId.value !== 0
      && activeStreamConversationId.value === normalizedConversationId
    )
    if (isOwnRoundRouteSync) {
      // 本轮消息由流式回调维护，这里不重载（重载会用历史覆盖流式中的消息对象）
      return
    }
    // 切到别的会话：放弃展示旧轮次（不停止后端任务），其事件不再写入新会话界面，
    // 新会话可以立即提问；切回旧会话时从历史恢复完整内容。
    abandonActiveStream()
    // 排队队列按会话存储：切会话后立即同步新会话的队列（不等下一轮轮询）。
    void chatQueue.refresh()
    if (hasHomeNewConversationQuery(route.query)) return
    if (!isAuthenticated.value || !isHomeRoute.value) return

    try {
      await reloadAssistantMessages(true, selectedConversationId.value)
      await externalRunStream.refreshProbe()
      await loadSelectedConversationName(selectedConversationId.value)
      await loadExecutionLocation(selectedConversationId.value)
      await nextTick(() => scrollChatToBottom())
    } catch (error) {
      console.error('Failed to reload messages when conversation_id changed:', error)
    }
  },
)

// 从「我的设备 → 使用此设备」进入时，URL 带了 device_id：同步为当前执行位置。
// 空串/缺省不在这里重置（历史会话由服务端 binding 决定）。
watch(
  () => route.query.device_id,
  (value) => {
    if (typeof value !== 'string') return
    const deviceId = value.trim()
    if (!deviceId) return
    executionScope.value = 'device'
    executionDeviceId.value = deviceId
    executionDeviceIdOverride.value = deviceId
  },
)

watch(
  () => messages.value.length,
  async () => {
    await nextTick(() => {
      collectHumanMessageElements()
      updateScrollToBottomButtonVisibility()
      updateScrollToBottomButtonHorizontalPosition()
    })
  },
)

watch(showScrollToBottomButton, async (visible) => {
  if (!visible) return
  await nextTick(() => {
    updateScrollToBottomButtonHorizontalPosition()
  })
})

const regenerateOpeningQuestions = async (message_id: string) => {
  if (!message_id) return

  try {
    await handleGenerateSuggestedQuestions(message_id)
    if (suggested_questions.value.length > 0) {
      opening_questions.value = suggested_questions.value.slice(0, 3)
    }
  } catch {
    resetOpeningQuestions()
  }
}

const loadAssistantIntroduction = async () => {
  if (!isHomeRoute.value || !isAuthenticated.value) return

  homeIntentApplied.value = false
  const intentApplied = await tryLoadHomeIntent()
  if (intentApplied) return

  introductionAbortController.value?.abort()
  const controller = new AbortController()
  introductionAbortController.value = controller
  const requestStartAt = Date.now()

  resetAssistantIntroduction()
  resetAssistantIntroductionMetrics()
  resetOpeningQuestions()
  let introductionBuffer = ''
  let finalizedIntroduction = ''
  let suggestedQuestionsMessageId = ''
  let renderScheduled = false

  const flushStreamingIntroduction = () => {
    renderScheduled = false
    if (!controller.signal.aborted && !homeIntentApplied.value && introductionBuffer.trim()) {
      assistantIntroduction.value = introductionBuffer
    }
  }

  const scheduleStreamingIntroductionRender = () => {
    if (renderScheduled) return
    renderScheduled = true
    if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(flushStreamingIntroduction)
      return
    }
    setTimeout(flushStreamingIntroduction, 16)
  }

  try {
    await handleGenerateAssistantAgentIntroduction((event_response) => {
      if (controller.signal.aborted || homeIntentApplied.value) return
      const event = event_response?.event
      const data = (event_response?.data || {}) as IntroductionStreamData

      if (event === 'intro_chunk') {
        introductionBuffer += data?.content || ''
        scheduleStreamingIntroductionRender()
      } else if (event === 'intro_done') {
        if (renderScheduled) {
          flushStreamingIntroduction()
        }

        const is_first_time = Boolean(data?.is_first_time)
        suggestedQuestionsMessageId = data?.suggested_questions_message_id || data?.message_id || ''
        if (!is_first_time) {
          const introduction = (data?.content || introductionBuffer || '').trim()
          if (introduction) {
            assistantIntroduction.value = introduction
            finalizedIntroduction = introduction
          }
        } else {
          finalizedIntroduction = (assistantIntroduction.value || '').trim()
        }

        const eventLatency = toPositiveNumber(data?.latency)
        const eventTokenCount = Math.floor(toNonNegativeNumber(data?.total_token_count))
        if (eventLatency > 0) {
          introductionLatency.value = Number(eventLatency.toFixed(2))
        }
        if (eventTokenCount > 0) {
          introductionTotalTokenCount.value = eventTokenCount
        }
      } else if (event === QueueEvent.error || event === 'error') {
        resetAssistantIntroduction()
        resetAssistantIntroductionMetrics()
      }
    }, controller.signal)

    if (controller.signal.aborted || homeIntentApplied.value) return
    const requestDurationMs = Math.max(Date.now() - requestStartAt, 0)
    normalizeIntroductionMetrics(requestDurationMs, finalizedIntroduction || introductionBuffer)
    await regenerateOpeningQuestions(suggestedQuestionsMessageId)

    // 默认不自动播放音频，用户可手动点击播放按钮
  } catch (error: unknown) {
    if (!(error instanceof Error && error.name === 'AbortError') && !homeIntentApplied.value) {
      resetAssistantIntroduction()
      normalizeIntroductionMetrics(Math.max(Date.now() - requestStartAt, 0))
      resetOpeningQuestions()
    }
  } finally {
    if (introductionAbortController.value === controller) {
      introductionAbortController.value = null
    }
  }
}

// 6.定义停止辅助 Agent 会话函数
const waitForRunTerminal = async (runId: string, timeoutMs = 10000): Promise<boolean> => {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const status = (await getChatRunStatus(runId)).data
      if (['completed', 'failed', 'cancelled'].includes(String(status?.status || ''))) {
        return true
      }
    } catch {
      // 状态查询失败不阻塞停止；继续轮询到超时
    }
    await new Promise((resolve) => setTimeout(resolve, 300))
  }
  return false
}

const handleStop = async (options: { pauseQueue?: boolean } = {}) => {
  const externalRunning = Boolean(chatQueueActiveRunId.value)
  if ((!assistantAgentChatLoading.value && !externalRunning) || stopRequestPending.value) {
    return
  }
  // 用户点「停止」= 整个任务停下来：排队队列同步冻结（跨端一致）；
  // 「立即发送（打断）」由排队选择弹窗显式传 pauseQueue=false，队列继续在下一轮消费。
  const pauseQueue = options.pauseQueue !== false
  roundStoppedByUser.value = true
  if (pauseQueue) void chatQueue.pause()
  stopRequestPending.value = true
  // 停止后不再保留待确认卡：后端已把确认记录收口为 cancelled，卡片留着只会误导
  toolConfirmationPrompt.value = null
  // 本轮流 id 优先；没有本端流时停止服务端派发的外部 run。
  const runId = activeRunId || String(chatQueueActiveRunId.value || '')
  const stoppedConversationId = selectedConversationId.value
  const controller = activeStreamAbortController
  let stopAccepted = false
  try {
    // 任务化对话：按 run 取消（同时会写 message 停止标记）。
    // 旧客户端/旧任务回退到 task_id 停止接口。
    if (runId) {
      // 停止请求本身也加超时：API/DB 抖动时不能让按钮永远停在“正在停止”。
      await Promise.race([
        stopChatRun(runId, { pauseQueue }).catch(() => null),
        new Promise((resolve) => setTimeout(resolve, 4000)),
      ])
      stopAccepted = true
    } else if (task_id.value) {
      await handleStopAssistantAgentChat(task_id.value)
      stopAccepted = true
    } else {
      controller?.abort()
      return
    }
  } catch {
    // run 可能已过期/自然结束：回退旧停止接口，至少把消息标成停止
    if (task_id.value) {
      try {
        await handleStopAssistantAgentChat(task_id.value)
        stopAccepted = true
      } catch {
        // 任务已自然结束（404）：继续走收尾刷新
      }
    }
  } finally {
    // 兜底：8 秒仍未收口（网络异常/旧任务）才主动断开订阅，避免界面一直转圈。
    if (controller) {
      window.setTimeout(() => {
        if (activeStreamAbortController === controller) {
          controller.abort()
        }
      }, 8000)
    }
    try {
      // 关键：不要在此 abort。abort 只关闭订阅，不会停止 Celery 执行，却会让
      // handleSubmit 的 finally 抢在 worker 落库前重拉历史，显示成空白。
      // 等 run 终态 + 本轮流收尾后再主动刷新一次，确保看到「已停止 + 已生成内容」。
      if (runId && stopAccepted) {
        const terminal = await waitForRunTerminal(runId, 8000)
        if (!terminal) {
          // 后端卡在外部调用/持久化时，普通 stop 可能迟迟不落终态；
          // 强制收口状态机，至少让 UI 和轮询不再停留在 running。
          try {
            await forceStopChatRun(runId, { pauseQueue })
            Message.warning(t('home.execution.forceStopped'))
          } catch {
            // 强制收口也失败：继续走本地断流兜底
          }
        }
      }
      await waitForRef(assistantAgentChatLoading)
      if (
        stoppedConversationId &&
        selectedConversationId.value === stoppedConversationId
      ) {
        try {
          await reloadAssistantMessages(true, stoppedConversationId)
        } catch {
          // 刷新失败时保留当前已展示内容；下次进入会话会重新加载
        }
      }
    } finally {
      stopRequestPending.value = false
    }
  }
}

/** 失败/超时后「继续执行」：以当前会话上下文继续未完成的任务。
 *
 * 对话历史里已有已完成的步骤与工具结果，模型按提示从中断处继续，不重跑已完成步骤。
 * 不走独立的 resume 接口，避免维护第二条流式管线；与普通提交共享停止/计费/落库语义。
 */
const handleResumeFailedRun = async () => {
  if (assistantAgentChatLoading.value) return
  const resumeToken = runResumeToken.value
  const failedRunId = runFailureRunId.value
  runFailureHint.value = ''
  runResumeToken.value = null
  if (resumeToken && failedRunId) {
    // 有 pending checkpoint：从断点继续（不重放已完成的工具/LLM 轮）
    query.value = t('home.execution.resumeAction')
    await handleSubmit({ resumeRunId: failedRunId })
    return
  }
  // 无断点：以会话上下文继续，必须携带原始任务（裸「继续」会被判为需澄清）
  const originalQuery = (lastUserMessage.value?.query || '').trim()
  query.value = originalQuery
    ? t('home.execution.resumePrompt', { query: originalQuery })
    : t('home.execution.resumePromptFallback')
  await handleSubmit()
}

/** 放弃展示当前流式轮次（切换/新建会话时调用）。
 *
 * 旧轮次可能仍在后台收尾（stop 是异步的），放弃展示后它的 SSE 事件不再写 UI，
 * 也不会再占用「当前会话能否发送」的判定；后端仍会照常执行与落库，
 * 切回旧会话时从历史恢复。返回是否确实放弃了一个活跃轮次。
 */
const abandonActiveStream = (): boolean => {
  if (activeStreamRequestId.value === 0) return false
  activeStreamRequestId.value = 0
  activeStreamConversationId.value = ''
  activeRunId = ''
  isStreamingResponse.value = false
  stopAutoScrollObserver()
  stopAutoScrollTicker()
  return true
}

const clearHomeNewConversationQuery = async () => {
  if (!hasHomeNewConversationQuery(route.query)) return
  await router.replace({
    path: '/home',
    query: stripHomeNewConversationQuery(route.query),
  })
}

type StartNewAssistantConversationOptions = {
  showSuccess?: boolean
  skipEmptyConversation?: boolean
  errorMessage?: string
}

const startNewAssistantConversation = async (
  options: StartNewAssistantConversationOptions = {},
) => {
  if (!ensureLogin()) return false
  if (isHandlingNewConversationRequest.value) return true

  try {
    isHandlingNewConversationRequest.value = true

    // 本次「新建」开始时的用户提交序号：异步清理期间若用户已发出新消息，
    // 说明出现了更新的意图，必须放弃后续清空（否则会把新消息/新会话一起清掉）。
    const submitSeqAtStart = userSubmitSequence

    const shouldSkipDelete = shouldSkipHomeConversationDelete({
      allowSkip: options.skipEmptyConversation === true,
      hasCompletedInitialHomeLoad: hasCompletedInitialHomeLoad.value,
      messagesLength: messages.value.length,
      selectedConversationId: selectedConversationId.value,
      isStreamingResponse: isStreamingResponse.value,
    })

    if (shouldSkipDelete) {
      return true
    }

    await handleStop()
    if (userSubmitSequence !== submitSeqAtStart) {
      // 停止旧轮次期间用户已发出新问题：把这次「新建」让位给更新的意图
      return false
    }
    // 停止是异步的：立刻放弃旧轮次的 UI 展示，避免它在切换过程中继续写新会话界面
    const abandonedRound = abandonActiveStream()
    await handleDeleteAssistantAgentConversation({
      showSuccess: options.showSuccess,
    })
    if (userSubmitSequence !== submitSeqAtStart) {
      // 删除期间用户已发出新问题：不要再清空界面
      return false
    }
    if (abandonedRound) {
      Message.info(t('home.messages.previousRoundStoppedForNewConversation'))
    }

    selectedConversationId.value = ''
    currentConversationName.value = ''
    message_id.value = ''
    task_id.value = ''
    suggested_questions.value = []
    shouldAutoScrollToBottom.value = true
    resetExecutionLocation()

    await syncRouteConversationId('')
    await reloadAssistantMessages(true, '')
    await loadAssistantIntroduction()
    emitRecentConversationsRefresh()
    return true
  } catch (error) {
    console.error('Failed to start new assistant conversation:', error)
    Message.error(options.errorMessage || t('home.messages.startNewConversationFailed'))
    return false
  } finally {
    isHandlingNewConversationRequest.value = false
  }
}

const handleHomeNewConversationRequest = async () => {
  if (!isHomeRoute.value || !hasHomeNewConversationQuery(route.query)) return false
  if (!isAuthenticated.value) {
    redirectToLogin()
    return true
  }

  // 先只摘「新建」标记（保留 conversation_id）：清理是异步的（停旧轮/删空会话），
  // 参数若一直留在路由里，期间用户发出的新消息会让 watcher 再次进入本函数，
  // 把刚发出的轮次当作「新建请求」清掉（2026-11-22 浏览器实测的卡死根因）。
  await router.replace({
    path: '/home',
    query: removeHomeNewConversationQuery(route.query),
  })

  // 本页已经发起轮次：说明「新建」已经发生且用户正在使用，不再清空/停止它
  if (isStreamingResponse.value || activeStreamRequestId.value !== 0) {
    return true
  }

  return await startNewAssistantConversation({
    showSuccess: false,
    skipEmptyConversation: true,
  })
}

watch(
  () => [
    isHomeRoute.value,
    isAuthenticated.value,
    route.query[HOME_NEW_CONVERSATION_QUERY_KEY],
  ],
  async () => {
    await handleHomeNewConversationRequest()
  },
)

watch(
  () => locale.value,
  async () => {
    if (!isHomeRoute.value) return
    if (!isAuthenticated.value) {
      resetAssistantIntroduction()
      resetOpeningQuestions()
      return
    }
    await loadAssistantIntroduction()
  },
)

//2.定义保存滚动高度函数
const saveScrollHeight = () => {
  const scrollerElement = scroller.value
  if (!scrollerElement) return
  scrollHeight.value = scrollerElement.scrollHeight
}

const getPrimaryScrollHost = () => {
  if (messages.value.length > 0) return scroller.value
  return emptyStateScroller.value
}

// 3.定义还原滚动高度函数
const restoreScrollPosition = () => {
  const scrollerElement = scroller.value
  if (!scrollerElement) return
  scrollerElement.scrollTop = scrollerElement.scrollHeight - scrollHeight.value
}

const scrollChatToBottom = () => {
  const scrollHost = getPrimaryScrollHost()
  if (!scrollHost) return
  scrollHost.scrollTop = scrollHost.scrollHeight
}

const updateScrollToBottomButtonVisibility = () => {
  if (messages.value.length <= 0) {
    showScrollToBottomButton.value = false
    return
  }

  const scrollerElement = scroller.value
  if (!scrollerElement) {
    showScrollToBottomButton.value = false
    return
  }

  const distanceToBottom =
    scrollerElement.scrollHeight - (scrollerElement.scrollTop + scrollerElement.clientHeight)

  showScrollToBottomButton.value = distanceToBottom > HUMAN_NAV_BOTTOM_DISTANCE_THRESHOLD
}

const updateScrollToBottomButtonHorizontalPosition = () => {
  const scrollerElement = scroller.value
  if (!scrollerElement) {
    scrollToBottomButtonCenterX.value = null
    return
  }

  const rect = scrollerElement.getBoundingClientRect()
  scrollToBottomButtonCenterX.value = rect.left + rect.width / 2
}

const handleViewportChange = () => {
  updateScrollToBottomButtonHorizontalPosition()
}

const collectHumanMessageElements = () => {
  const scrollerElement = scroller.value
  if (!scrollerElement) {
    humanMessageElements.value = []
    currentHumanMessageIndex.value = -1
    return
  }

  const elements = Array.from(
    scrollerElement.querySelectorAll<HTMLElement>('[data-human-message-anchor="true"]'),
  )
  humanMessageElements.value = elements
  if (elements.length === 0) {
    currentHumanMessageIndex.value = -1
    return
  }

  updateCurrentHumanMessageIndex()
}

const updateCurrentHumanMessageIndex = () => {
  const scrollerElement = scroller.value
  const elements = humanMessageElements.value
  if (!scrollerElement || elements.length === 0) {
    currentHumanMessageIndex.value = -1
    return
  }

  const scrollerRect = scrollerElement.getBoundingClientRect()
  const focusY = scrollerRect.top + Math.min(scrollerRect.height * 0.35, 180)

  let bestIndex = 0
  let bestDistance = Number.POSITIVE_INFINITY
  elements.forEach((element, index) => {
    const rect = element.getBoundingClientRect()
    const distance = Math.abs(rect.top - focusY)
    if (distance < bestDistance) {
      bestDistance = distance
      bestIndex = index
    }
  })

  currentHumanMessageIndex.value = bestIndex
}

const scrollToBottomWithEasing = () => {
  const scrollerElement = scroller.value
  if (!scrollerElement) return

  shouldAutoScrollToBottom.value = true
  const targetScrollTop = scrollerElement.scrollHeight
  const distance = targetScrollTop - scrollerElement.scrollTop
  const duration = calculateScrollDuration(distance)

  smoothScroll(scrollerElement, targetScrollTop, duration, () => {
    updateScrollToBottomButtonVisibility()
    updateCurrentHumanMessageIndex()
  })
}

const scrollToHumanMessageByIndex = (index: number) => {
  const scrollerElement = scroller.value
  const targetElement = humanMessageElements.value[index]
  if (!scrollerElement || !targetElement) return

  shouldAutoScrollToBottom.value = false
  const targetScrollTop = Math.max(targetElement.offsetTop - 8, 0)
  const distance = targetScrollTop - scrollerElement.scrollTop
  const duration = calculateScrollDuration(distance)

  smoothScroll(scrollerElement, targetScrollTop, duration, () => {
    currentHumanMessageIndex.value = index
    updateScrollToBottomButtonVisibility()
  })
}

let scrollToBottomScheduled = false
let autoScrollTicker: number | null = null
let autoScrollObserver: MutationObserver | null = null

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

const stopAutoScrollObserver = () => {
  if (autoScrollObserver) {
    autoScrollObserver.disconnect()
    autoScrollObserver = null
  }
}

const startAutoScrollObserver = () => {
  if (typeof window === 'undefined') return
  if (autoScrollObserver) return
  const scrollerElement = scroller.value
  if (!scrollerElement) return

  autoScrollObserver = new MutationObserver(() => {
    if (!isStreamingResponse.value || !shouldAutoScrollToBottom.value) return
    scrollChatToBottom()
  })

  autoScrollObserver.observe(scrollerElement, {
    childList: true,
    subtree: true,
    characterData: true,
  })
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

      // 二次贴底，覆盖内容高度在下一帧继续增长的场景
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

const interruptAutoScrollOnWheel = (deltaX: number, deltaY: number) => {
  if (!isStreamingResponse.value) return
  const hasScrollDelta = Math.abs(deltaX) > 0 || Math.abs(deltaY) > 0
  if (!hasScrollDelta) return
  shouldAutoScrollToBottom.value = false
  stopAutoScrollObserver()
  stopAutoScrollTicker()
}

const canScrollWithDelta = (element: HTMLElement, deltaY: number) => {
  if (deltaY === 0) return false
  if (element.scrollHeight <= element.clientHeight) return false
  if (deltaY < 0) return element.scrollTop > 0
  return element.scrollTop + element.clientHeight < element.scrollHeight
}

const handleHomePageWheel = (event: WheelEvent) => {
  const pageElement = homePageRef.value
  if (!pageElement) return

  const scrollHost = getPrimaryScrollHost()
  if (!scrollHost) return
  const target = event.target
  if (target instanceof Node && scrollHost.contains(target)) return
  if (!canScrollWithDelta(scrollHost, event.deltaY)) return

  event.preventDefault()
  interruptAutoScrollOnWheel(event.deltaX, event.deltaY)
  scrollHost.scrollTop += event.deltaY
}

const handleScrollerWheel = (event: WheelEvent) => {
  interruptAutoScrollOnWheel(event.deltaX, event.deltaY)
}

// 4.定义滚动函数
const handleScroll = (event: Event) => {
  const target = event.target as HTMLElement | null
  if (!target) return
  const { scrollTop } = target

  updateScrollToBottomButtonVisibility()
  updateScrollToBottomButtonHorizontalPosition()
  updateCurrentHumanMessageIndex()

  if (
    scrollTop <= 0 &&
    !isStreamingResponse.value &&
    !getAssistantAgentMessagesWithPageLoading.value
  ) {
    saveScrollHeight()
    void (async () => {
      await reloadAssistantMessages(false)
      restoreScrollPosition()
      await nextTick(() => {
        collectHumanMessageElements()
        updateScrollToBottomButtonVisibility()
        updateScrollToBottomButtonHorizontalPosition()
      })
    })()
  }
}

// 5.定义输入框提交函数
const handleSubmit = async (options?: { resumeRunId?: string; fromQueue?: boolean }) => {
  // 新一轮开始：关闭上一轮的失败提示（未点「继续执行」也视为放弃）
  runFailureHint.value = ''
  runResumeToken.value = null
  runFailureRunId.value = ''
  roundStoppedByUser.value = false
  // 5.1 检测是否录入了query，如果没有则结束（断点续跑不要求用户输入）
  if (!options?.resumeRunId && query.value.trim() === '') {
    Message.warning(t('home.messages.emptyQueryWarning'))
    return
  }

  if (voiceStreaming.value) {
    Message.warning(t('home.messages.pendingQueryWarning'))
    return
  }

  if (!isAuthenticated.value) {
    handleShowLoginModal()
    return
  }

  // 5.2 检测上次提问是否结束：仅在**当前会话**仍有未结束的轮次时拦截。
  // 用户切换/新建会话后，上一轮仍在后台收尾（已放弃展示），不应阻塞新会话的提问
  // （历史行为：全局 loading 单值 → 上一轮不结束则全站发不出消息）。
  if (
    Boolean(chatQueueActiveRunId.value) ||
    shouldBlockSubmit({
      isChatLoading: assistantAgentChatLoading.value,
      activeRequestId: activeStreamRequestId.value,
      activeConversationId: activeStreamConversationId.value,
      selectedConversationId: selectedConversationId.value,
    })
  ) {
    // 当前会话仍在执行（含服务端派发的外部 run）：弹「立即发送 / 排队等待」。
    if (!options?.fromQueue) {
      chatQueue.openChoice({
        query: query.value,
        imageUrls: [...image_urls.value],
        audioUrls: [...audio_urls.value],
        videoUrls: [...video_urls.value],
      })
    } else {
      Message.warning(t('home.messages.pendingQueryWarning'))
    }
    return
  }
  if (image_urls.value.length > 0 && !canAssistantImageInput.value) {
    Message.warning(t('home.messages.imageUnsupportedWarning'))
    return
  }
  if (image_urls.value.length > 0 && !canAssistantImageInput.value) {
    Message.warning('当前辅助 Agent 不支持图片输入，请移除图片后重试')
    return
  }

  // 5.3 满足条件，处理正式提问的前置工作，涵盖：清空建议问题、删除消息id、任务id
  userSubmitSequence += 1
  suggested_questions.value = []
  message_id.value = ''
  task_id.value = ''
  activeRunId = ''
  shouldAutoScrollToBottom.value = true
  billingEvents.value = []
  toolConfirmationPrompt.value = null
  // 已允许读取（confirmed）的卡片在「自动重发上一问」期间保留，提示正在重新提问；
  // 用户直接发起的新提问（pending 态卡片）则被新一轮流替换/清空。
  if (memoryConfirmationPrompt.value?.status !== 'confirmed') {
    memoryConfirmationPrompt.value = null
  }
  scheduleSuggestion.value = null
  stopAudioStream()

  // 5.4 往消息列表中添加基础人类消息
  messages.value.unshift(
    withChatRenderId(
      {
        id: '',
        conversation_id: '',
        query: query.value,
        image_urls: image_urls.value,
        audio_urls: audio_urls.value,
        video_urls: video_urls.value,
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
      'home-assistant-message',
    ),
  )
  await nextTick(() => {
    startAutoScrollTicker()
    startAutoScrollObserver()
    scrollChatToBottom()
  })

  // 5.5 初始化推理过程数据，并清空输入数据
  let streamState: StreamState = {
    position: 0,
    message_id: message_id.value,
    task_id: task_id.value,
    conversation_id: selectedConversationId.value,
    billingEvents: [],
  }
  const requestStartAt = Date.now()
  // 新建会话轮次：URL 没有 conversation_id，或刚点了「新建会话」。
  // 必须显式告诉后端，否则后端会复用账号当前会话，新消息继续写进旧会话。
  const startsNewConversation =
    !normalizeConversationId(selectedConversationId.value) ||
    hasHomeNewConversationQuery(route.query)
  // 本轮次标识：回调与收尾都据此判定「本轮是否仍属于当前展示的会话」
  const requestId = ++streamRequestSequence
  activeStreamRequestId.value = requestId
  activeStreamConversationId.value = selectedConversationId.value
  isStreamingResponse.value = true
  const humanQuery =
    query.value || (options?.resumeRunId ? t('home.execution.resumeAction') : '')
  const humanImageUrls = image_urls.value
  // 附件必须**在清空之前**快照：下面几行会把 ref 置空，
  // 若在调用处再读 audio_urls.value 就永远是空数组（真机验证抓到过）。
  const humanAttachments = {
    audio_urls: [...audio_urls.value],
    video_urls: [...video_urls.value],
    file_urls: [...document_keys.value],
  }
  if (humanQuery.trim()) {
    lastUserMessage.value = { query: humanQuery, image_urls: [...humanImageUrls] }
  }
  query.value = ''
  image_urls.value = []
  audio_urls.value = []
  video_urls.value = []
  document_keys.value = []
  document_names.value = []

  // 本轮 SSE 中止器：与 stop 按钮共享（见 activeStreamAbortController 声明）。
  const abortController = new AbortController()
  activeStreamAbortController = abortController

  // 5.6 发起请求（普通提交 / 断点续跑共用同一套流处理）
  // 已消费的原始帧数：流断开后用 after=该值断点续传（合成引导帧不计）。
  let consumedFrames = 0
  const onStreamEvent = (event_response: Record<string, unknown>) => {
        if (!isSyntheticFrame(event_response)) consumedFrames += 1
        // run 引导帧（event: ping）与后续任意帧都可能带 run_id：必须最先捕获，
        // 不能依赖「当前消息是否还在列表里」——切会话/历史刷新可能短暂替换列表，
        // 漏掉 run_id 会让停止退化到旧接口（只能等模型自己停）。
        const eventData = event_response?.data as { run_id?: string } | undefined
        if (eventData?.run_id) activeRunId = String(eventData.run_id)
        // 已放弃展示的轮次（用户切换/新建了会话）：忽略 UI 更新，避免旧轮次的事件
        // 写进新会话的消息；后端仍会执行并落库，切回旧会话时从历史恢复。
        if (activeStreamRequestId.value !== requestId) return
        const currentMessage = messages.value[0] as StreamMessage | undefined
        if (!currentMessage) return

        const streamResult = applyChatStreamEvent(currentMessage, event_response, streamState)
        streamState = streamResult.state

        // 失败/超时：记录可读原因，流结束后显示「继续执行」提示条。
        // 用户主动停止走 agent_end/stop，不在这里提示。
        if (
          event_response?.event === QueueEvent.error ||
          event_response?.event === QueueEvent.timeout
        ) {
          const failureData = event_response?.data as {
            observation?: string
            resume_token?: Record<string, string>
          } | undefined
          runFailureHint.value = String(failureData?.observation || '')
          runResumeToken.value = failureData?.resume_token || null
          runFailureRunId.value = activeRunId
        }

        if (event_response?.event === QueueEvent.scheduleSuggestion) {
          scheduleSuggestion.value = event_response.data as ScheduleSuggestion
        }

        if (message_id.value === '' && streamResult.state.message_id) {
          task_id.value = streamResult.state.task_id
          message_id.value = streamResult.state.message_id
        }

        // 会话 id 可能晚于首帧出现（或首帧 conversation_id 为空）：只要拿到且与
        // 地址栏不一致，就同步路由与当前会话归属，避免刷新后丢失刚发的会话。
        const latestConversationId = normalizeConversationId(
          streamResult.state.conversation_id,
        )
        if (
          latestConversationId &&
          latestConversationId !== normalizeConversationId(route.query.conversation_id)
        ) {
          selectedConversationId.value = latestConversationId
          // 首轮由服务端创建会话：同步活跃轮次的会话归属，
          // 保证同一会话内仍然禁止并发（否则会被误判为"已切换会话"而放行）
          activeStreamConversationId.value = latestConversationId
          void syncRouteConversationId(latestConversationId)
          void loadSelectedConversationName(latestConversationId)
          emitRecentConversationsRefresh()
        }

        if (streamResult.didUpdate) {
          billingEvents.value = streamResult.state.billingEvents
          accumulateSessionCredits(String(message_id.value || ''))
          if (streamResult.state.toolConfirmationPrompt) {
            toolConfirmationPrompt.value = streamResult.state.toolConfirmationPrompt
          }
          if (streamResult.state.memoryConfirmationPrompt) {
            memoryConfirmationPrompt.value = streamResult.state.memoryConfirmationPrompt
          }
          if (streamResult.state.clarifyPrompt) {
            clarifyPrompt.value = streamResult.state.clarifyPrompt
          }
          scheduleScrollToBottom()
        }
  }

  try {
    if (options?.resumeRunId) {
      // 断点续跑：后端从 pending checkpoint 继续，不注入新的用户输入
      await resumeAssistantAgentChat(
        options.resumeRunId,
        onStreamEvent,
        abortController.signal,
      )
    } else {
      await handleAssistantAgentChat(
        humanQuery,
        humanImageUrls,
        selectedConversationId.value,
        onStreamEvent,
        abortController.signal,
        executionDeviceIdOverride.value,
        startsNewConversation,
        // 音频/视频/文档附件必须随请求下发（2026-12-04 修断链：
        // 此前只发 image_urls，上传成功的音视频从未到过后端）
        humanAttachments,
      )
    }
  } catch (error) {
    // 用户主动停止导致的 AbortError 是预期路径，不作为请求失败提示。
    if (!abortController.signal.aborted && activeRunId) {
      // 断网/连接中断：run 已创建，用游标断点续传（复用 GET /runs/<id>/stream）。
      const resumed = await connectRunStream({
        runId: activeRunId,
        after: consumedFrames,
        signal: abortController.signal,
        onEvent: onStreamEvent,
        onCursor: (cursor) => {
          consumedFrames = cursor
        },
      })
      if (resumed.reason === 'exhausted' || resumed.reason === 'gone') {
        Message.warning(t('home.execution.streamInterrupted'))
        // 续传耗尽 = 连接层没恢复：上报探针，恢复后会自动重接管本轮的 run
        const { reportConnectionFailure } = await import('@/shared/services/connection-watchdog')
        reportConnectionFailure('chat-stream')
      }
    } else if (!abortController.signal.aborted) {
      throw error
    }
  } finally {
    if (activeStreamAbortController === abortController) {
      activeStreamAbortController = null
    }
    // 中止轮次不再保留待确认卡（后端 _wait_for_confirmation 已按停止收口）
    const pendingToolPrompt = toolConfirmationPrompt.value as ToolConfirmationPrompt | null
    if (abortController.signal.aborted && pendingToolPrompt?.status === 'pending') {
      toolConfirmationPrompt.value = null
    }
    // 仅当本轮仍是当前展示的轮次时才收尾 UI（被放弃展示的旧轮次不得复位新轮次的状态）
    const isActiveRound = activeStreamRequestId.value === requestId
    // finally 会清空 activeRunId，先留下本轮 run_id 供终态兜底查询
    const runIdForFinalCheck = activeRunId
    if (isActiveRound) {
      activeStreamRequestId.value = 0
      activeStreamConversationId.value = ''
      activeRunId = ''
      isStreamingResponse.value = false
      stopAutoScrollObserver()
      stopAutoScrollTicker()
      const requestDurationMs = Math.max(Date.now() - requestStartAt, 0)
      normalizeMessageMetrics(messages.value[0] as MessageMetrics, requestDurationMs)
      // 兜底：流结束但没有 error 帧（worker 崩溃/重启等）时按 run 终态提示，
      // 避免用户只看到「什么都没发生」；用户主动停止不提示。
      if (
        runIdForFinalCheck &&
        !abortController.signal.aborted &&
        !runFailureHint.value
      ) {
        void (async () => {
          try {
            await new Promise((resolve) => window.setTimeout(resolve, 800))
            const status = (await getChatRunStatus(runIdForFinalCheck)).data
            if (status?.status === 'failed') {
              runFailureHint.value =
                String(status.error || '') || t('home.execution.failureFallback')
              runResumeToken.value =
                (status.resume_token as Record<string, string> | undefined) || null
              runFailureRunId.value = runIdForFinalCheck
            }
          } catch {
            // 状态查询失败：不制造新的错误提示
          }
        })()
      }
    }
    // 「允许读取 → 重发上一问」这一轮流结束后，收起已允许态提示卡片；
    // 若本轮又命中了新的机密记忆，卡片已是新的 pending 态，保持不变。
    if (isActiveRound && memoryConfirmationPrompt.value?.status === 'confirmed') {
      memoryConfirmationPrompt.value = null
    }
    // 小钰可能在本轮调用 account_set_theme：回复结束后同步一次账号主题
    void refreshThemeFromServer()
  }

  // 聊天响应完成后，重新加载消息以确保数据同步
  // 注意：这个操作应该在 finally 块外执行，避免错误被吞掉
  if (message_id.value && selectedConversationId.value && activeStreamRequestId.value === 0) {
    try {
      await reloadAssistantMessages(true, selectedConversationId.value)
    } catch (error) {
      // 重新加载消息失败时，不影响用户体验
      console.error('Failed to reload messages:', error)
    }
  }

  // 5.7 发起API请求获取建议问题列表
  if (message_id.value) {
    await handleGenerateSuggestedQuestions(message_id.value)
    setTimeout(() => {
      scheduleScrollToBottom()
    }, 100)
  }

  // 回复完成不再自动朗读（2026-10-07 按产品要求改为**手动**）：朗读只经消息上的
  // 播放按钮触发（startAudioStream 保留，供手动播放）。实时语音模式仍由语音会话自行朗读。

  // 队列驱动：本轮结束（正常完成/失败）后自动发送下一条排队消息；
  // 用户主动停止不自动续跑（队列已在停止时冻结，需显式点「继续发送」）。
  chatQueue.notifyRoundFinished({ stoppedByUser: roundStoppedByUser.value })
}

// 5.8 对话排队：消费下一条（hook 已认领，这里只负责复用既有发送链路）
const sendQueuedMessage = (item: ChatQueueItem): boolean => {
  // hook 只在空闲时认领；这里再兜底一次，避免与用户手动发送撞在一起。
  if (assistantAgentChatLoading.value) return false
  query.value = item.query
  image_urls.value = [...(item.image_urls || [])]
  // 不等待整轮结束：SSE 建立即视为已发起（hook 随后 ack）。
  void handleSubmit({ fromQueue: true }).catch(() => {})
  return true
}

/** 选择「排队等待」：入队成功后清空输入（内容已安全落到服务端队列）。 */
const handleQueueChoice = async () => {
  const ok = await chatQueue.chooseQueue()
  if (!ok) return
  query.value = ''
  image_urls.value = []
  Message.success(t('chat.queue.enqueued'))
}

/** 选择「立即发送（打断）」：冻结队列 → 停止当前任务 → 等收口 → 恢复标记 → 发送新消息。 */
const handleQueueInterrupt = async () => {
  const pending = chatQueue.consumePending()
  if (!pending) return
  query.value = pending.query
  image_urls.value = [...(pending.imageUrls || [])]
  // 先暂停：旧 run 收口时服务端不会抢先派发下一条；新 run 结束再由服务端派发。
  await handleStop()
  await waitForRef(assistantAgentChatLoading)
  await chatQueue.resume()
  roundStoppedByUser.value = false
  await handleSubmit()
}

// 服务端派发的排队任务：本端打开该会话时逐字接管（与手动发送同一套事件渲染）。
// 运行中创建空占位并 after=0 回放；结束时 reload 历史替换占位。
let externalRunConversationId = ''

// 进入会话时恢复「进行中的 run」：探测收敛在 useExternalRunStream 的 probeActiveRun，
// 历史加载完成后调用 refreshProbe（探测早于历史加载会让占位被历史覆盖）。
const externalRunStream = useExternalRunStream({
  getConversationId: () => selectedConversationId.value,
  isOwnStreaming: () =>
    assistantAgentChatLoading.value &&
    activeStreamConversationId.value === selectedConversationId.value,
  activeRunId: chatQueueActiveRunId,
  activeMessageId: chatQueueActiveMessageId,
  probeActiveRun: probeConversationActiveRun,
  ensureMessage: async ({ runId, messageId }) => {
    const cid = String(selectedConversationId.value || '').trim()
    if (!cid) return null
    const existing = messages.value.find(
      (item) => String(item.id || '') === messageId,
    )
    if (existing) {
      // 历史里已有这条消息：清空已落库的进度列表，由 after=0 回放重建。
      // 直接返回 null 会让「进行中的步骤」永远看不到（刷新/换入口实测）。
      existing.agent_thoughts = []
      return existing as unknown as Record<string, unknown>
    }
    let queryText = ''
    try {
      const status = (await getChatRunStatus(runId)).data as
        | { query?: string }
        | undefined
      queryText = String(status?.query || '')
    } catch {
      // 取不到原始目标时用占位文案，不影响流式渲染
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
    await nextTick()
    startAutoScrollTicker()
    scheduleScrollToBottom()
    // **必须返回数组里的那个对象**：`messages.value` 是响应式数组，unshift 后
    // 元素会被包成 Proxy；返回原始 `placeholder` 会让后续 applyChatStreamEvent
    // 改到未托管的对象上——帧收到了（stream 200）但界面永不更新
    // （2026-12-01 实测：换端打开同一会话，界面 5 秒内 html 长度零变化）。
    return (messages.value[0] ?? placeholder) as unknown as Record<string, unknown>
  },
  onEvent: (event, message, state) => {
    const streamResult = applyChatStreamEvent(
      message as never,
      event as never,
      state,
    )
    if (streamResult.didUpdate) {
      billingEvents.value = streamResult.state.billingEvents
      if (streamResult.state.toolConfirmationPrompt) {
        toolConfirmationPrompt.value = streamResult.state.toolConfirmationPrompt
      }
      if (streamResult.state.memoryConfirmationPrompt) {
        memoryConfirmationPrompt.value =
          streamResult.state.memoryConfirmationPrompt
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
      await reloadAssistantMessages(true, selectedConversationId.value)
    } catch {
      // 刷新失败时保留已渲染内容；下次进入会话会重新加载
    }
    externalRunConversationId = ''
  },
})

const handleConfirmTool = async (id: string, remember = false) => {
  try {
    await confirmToolConfirmation(id, remember)
    // 确认即收起确认卡：执行进度由对话内的工具调用卡承载。历史行为是在卡片里
    // 回填「任务执行中，请稍候…」并停留，用户必须再点「知道了」才消失，
    // 白白占用一大块屏幕（2026-10-30 用户实测反馈）。
    toolConfirmationPrompt.value = null
  } catch {
    // 确认失败时保留卡片并恢复为可操作状态，避免用户误以为已放行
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
    // 取消失败时保留卡片，用户可重试
  }
}

const handleDismissToolConfirmation = () => {
  toolConfirmationPrompt.value = null
}

// 允许读取机密记忆：后端写入 30 分钟授权后，用既有发送链路（handleSubmitQuestion
// → handleSubmit）自动重发上一问，命中同一批记忆时即可直接注入。
const handleAllowMemoryConfirmation = async (pin = '') => {
  const prompt = memoryConfirmationPrompt.value
  if (!prompt) return

  // 已设置隐私密码：允许读取机密记忆前必须先验证本人
  if (memoryPrivacyEnabled.value) {
    if (!/^\d{6}$/.test(pin.trim())) {
      Message.warning(t('memoryConfirmation.pinInvalid'))
      return
    }
    try {
      const verified = await verifyPrivacyPin(pin.trim(), 'secret_reveal')
      setPrivacyUnlock('secret_reveal', verified.token, verified.expires_at)
    } catch {
      Message.error(t('memoryConfirmation.verifyFailed'))
      return
    }
  }

  // 与 handleSubmit 同一判定：仅当当前会话仍有活跃轮次时才算「上一问未结束」
  if (shouldBlockSubmit({
    isChatLoading: assistantAgentChatLoading.value,
    activeRequestId: activeStreamRequestId.value,
    activeConversationId: activeStreamConversationId.value,
    selectedConversationId: selectedConversationId.value,
  })) {
    Message.warning(t('home.messages.pendingQueryWarning'))
    return
  }

  memoryConfirmationLoading.value = true
  try {
    await confirmMemoryConfirmation(prompt.confirmation_id)
  } catch {
    memoryConfirmationPrompt.value = null
    Message.warning(t('memoryConfirmation.expired'))
    return
  } finally {
    memoryConfirmationLoading.value = false
  }

  memoryConfirmationPrompt.value = { ...prompt, status: 'confirmed' }

  const last = lastUserMessage.value
  if (!last?.query) {
    // 极端兜底（理论上卡片只会在追问链路中出现）：提示用户自行再问一次
    memoryConfirmationPrompt.value = null
    Message.success(t('memoryConfirmation.allowed'))
    return
  }

  if (last.image_urls.length > 0) {
    image_urls.value = [...last.image_urls]
  }
  try {
    await handleSubmitQuestion(last.query)
  } catch {
    Message.error(t('common.request.requestFailed'))
  } finally {
    // 重发结束收起已允许态卡片；若新一轮又命中机密记忆，卡片已是新的 pending 态
    if (memoryConfirmationPrompt.value?.status === 'confirmed') {
      memoryConfirmationPrompt.value = null
    }
  }
}

const handleDenyMemoryConfirmation = async () => {
  const prompt = memoryConfirmationPrompt.value
  if (!prompt) return

  memoryConfirmationLoading.value = true
  try {
    await cancelMemoryConfirmation(prompt.confirmation_id)
  } catch {
    // 记录已过期/不存在：与拒绝一样直接收起卡片
    Message.warning(t('memoryConfirmation.expired'))
  } finally {
    memoryConfirmationLoading.value = false
    memoryConfirmationPrompt.value = null
  }
}

const handleDismissScheduleSuggestion = () => {
  scheduleSuggestion.value = null
}

const handleClearConversation = async () => {
  const started = await startNewAssistantConversation({
    showSuccess: true,
    errorMessage: t('home.messages.clearConversationFailed'),
  })
  if (started) {
    await clearHomeNewConversationQuery()
  }
}

// 消息反馈：由 AiMessage 内的评价卡片统一处理（1-5 星 + 文字）
// 点击推荐 Agent：以该 Agent 的名称作为提问提交，复用现有对话链路
const handleSelectRecommendedAgent = (agent: HomeIntentRecommendedAgent) => {
  const name = String(agent?.name || '').trim()
  if (!name) return
  void handleSubmitQuestion(name)
}

// 模糊提问澄清：选 A/B → 拼成自包含问题直接发送；选「都不是」→ 回填原问题让用户补充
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
  // 回填原问题：用户在这个基础上说清楚即可，不用重打一遍
  if (prompt?.query) query.value = prompt.query
}

// 7.定义问题提交函数
/**
 * 重新生成最新一轮回答：软删该条 AI 消息 → 复用提交管线重发同一 prompt。
 * 仅对最新一条开放（中间消息重生成会让后续轮次仍留在上下文里，语义错误）。
 */
const handleRegenerateAnswer = async (item: Record<string, unknown>) => {
  if (assistantAgentChatLoading.value) return
  const cid = String(item.conversation_id || selectedConversationId.value || '')
  const mid = String(item.id || '')
  const question = String(item.query || '').trim()
  if (!mid || !question) {
    Message.warning(t('chat.composer.regenerateUnavailable'))
    return
  }
  try {
    if (cid) await deleteMessage(cid, mid)
    await reloadAssistantMessages(false)
    await handleSubmitQuestion(question)
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('chat.composer.regenerateFailed')))
  }
}

const handleSubmitQuestion = async (question: string) => {
  if (!isAuthenticated.value) {
    query.value = question
    handleShowLoginModal()
    return
  }

  // 1.将问题同步到query中
  query.value = question

  // 2.触发handleSubmit函数
  await handleSubmit()
}

// 8.定义文件上传触发器
const handleTriggerFileInput = () => {
  if (!ensureLogin()) return
  // 菜单单一入口：打开系统文件框，类型分流交给 handleAttachmentFileChange
  fileInput.value?.click()
}

// 10.开始录音处理器
const handleStartRecord = async () => {
  if (!ensureLogin()) return

  // barge-in：开始录音即打断当前语音播报和仍在运行的 Agent 响应，
  // 让下一轮模型从上下文中感知“上一条回复被用户打断”。
  stopAudioStream()
  if (task_id.value && assistantAgentChatLoading.value) {
    await handleStopAssistantAgentChat(task_id.value)
    await waitForRef(assistantAgentChatLoading)
  }

  // 10.1 创建AudioRecorder
  recorder = new AudioRecorder()

  // 10.2 开始录音并记录录音状态
  try {
    isRecording.value = true
    await recorder.start()
    Message.success(t('home.messages.startRecordingSuccess'))
  } catch {
    Message.error(t('home.messages.recordingFailed'))
    isRecording.value = false
  }
}

// 11.停止录音处理器
const handleStopRecord = async () => {
  if (recorder) {
    try {
      // 11.1 等待录音停止并获取录音数据
      await recorder.stop()
      audioBlob.value = recorder.getWAVBlob()

      // 11.2 调用语音转文本处理器并将文本填充到query中
      await handleAudioToText(audioBlob.value)
      query.value = text.value
      if (task_id.value && assistantAgentChatLoading.value) {
        await handleStopAssistantAgentChat(task_id.value)
        await waitForRef(assistantAgentChatLoading)
      }
      if (voiceMode.value && text.value.trim()) {
        await handleSubmit()
      }
    } catch {
      Message.error(t('home.messages.recordingFailed'))
    } finally {
      isRecording.value = false // 标记为停止录音
    }
  }
}

const handleVoiceError = () => {
  Message.error(t('home.messages.recordingFailed'))
}

const handleVoiceTurnStart = async (text: string) => {
  const queryText = String(text || '').trim()
  if (!queryText || !voiceMode.value || voiceStreaming.value) return

  voiceStreaming.value = true
  voiceMessageStarted.value = true
  // 语音轮次同样占用「活跃轮次」标识：切会话时其事件不再写入新界面
  voiceStreamRequestId = ++streamRequestSequence
  activeStreamRequestId.value = voiceStreamRequestId
  activeStreamConversationId.value = selectedConversationId.value
  isStreamingResponse.value = true
  suggested_questions.value = []
  message_id.value = ''
  task_id.value = ''
  billingEvents.value = []
  toolConfirmationPrompt.value = null
  if (memoryConfirmationPrompt.value?.status !== 'confirmed') {
    memoryConfirmationPrompt.value = null
  }
  lastUserMessage.value = { query: queryText, image_urls: [] }
  scheduleSuggestion.value = null
  stopAudioStream()

  // 语音轮次不再向主消息列表插入「孤立用户消息」：S2S 的回复只走语音坞
  // （rt.agent / rt.pcm），插一条用户消息会留下永远没有回复的半个轮次。
  // 任务型语音（handoff 到 Agent）由后端创建真实会话与消息，会话列表仍完整可见。
  voiceStreamState.value = {
    position: 0,
    message_id: '',
    task_id: '',
    conversation_id: selectedConversationId.value,
    billingEvents: [],
  }
  await nextTick(() => {
    startAutoScrollTicker()
    startAutoScrollObserver()
    scrollChatToBottom()
  })
}

const handleVoiceStreamEvent = (payload: { event: string; data: Record<string, unknown> }) => {
  if (!voiceStreaming.value || !voiceStreamState.value) return
  // 已放弃展示的轮次（用户切换了会话）：忽略 UI 更新，避免污染新会话界面
  if (activeStreamRequestId.value !== voiceStreamRequestId) return
  const currentMessage = messages.value[0] as StreamMessage | undefined
  if (!currentMessage) return

  const streamResult = applyChatStreamEvent(
    currentMessage,
    { event: payload.event, data: payload.data } as StreamEventResponse,
    voiceStreamState.value,
  )
  voiceStreamState.value = streamResult.state

  if (message_id.value === '' && streamResult.state.message_id) {
    task_id.value = streamResult.state.task_id
    message_id.value = streamResult.state.message_id

    const latestConversationId = normalizeConversationId(streamResult.state.conversation_id)
    if (latestConversationId) {
      selectedConversationId.value = latestConversationId
      void syncRouteConversationId(latestConversationId)
      void loadSelectedConversationName(latestConversationId)
      emitRecentConversationsRefresh()
    }
  }

  if (streamResult.didUpdate) {
    billingEvents.value = streamResult.state.billingEvents
    accumulateSessionCredits(String(message_id.value || ''))
    if (streamResult.state.toolConfirmationPrompt) {
      toolConfirmationPrompt.value = streamResult.state.toolConfirmationPrompt
    }
    if (streamResult.state.memoryConfirmationPrompt) {
      memoryConfirmationPrompt.value = streamResult.state.memoryConfirmationPrompt
    }
    scheduleScrollToBottom()
  }
}

const handleVoiceTurnComplete = async () => {
  const completedMessageId = message_id.value
  const isActiveRound = (
    voiceStreamRequestId !== 0
    && activeStreamRequestId.value === voiceStreamRequestId
  )
  voiceStreaming.value = false
  voiceMessageStarted.value = false
  voiceStreamState.value = null
  if (isActiveRound) {
    activeStreamRequestId.value = 0
    activeStreamConversationId.value = ''
    isStreamingResponse.value = false
    stopAutoScrollObserver()
    stopAutoScrollTicker()
  }
  try {
    if (completedMessageId && selectedConversationId.value) {
      await reloadAssistantMessages(true, selectedConversationId.value)
    }
  } catch (error) {
    console.error('Failed to refresh messages after voice turn:', error)
  }
  if (completedMessageId) {
    await handleGenerateSuggestedQuestions(completedMessageId)
  }
}

watch(voiceMode, (active) => {
  if (!active) {
    stopAudioStream()
    if (voiceStreaming.value) {
      const isActiveRound = (
        voiceStreamRequestId !== 0
        && activeStreamRequestId.value === voiceStreamRequestId
      )
      voiceStreaming.value = false
      voiceMessageStarted.value = false
      voiceStreamState.value = null
      if (isActiveRound) {
        activeStreamRequestId.value = 0
        activeStreamConversationId.value = ''
        isStreamingResponse.value = false
      }
    }
  }
})

// 站点备案：展示逻辑统一在 shared/components/SiteFilingFooter.vue +
// shared/hooks/use-site-filing.ts（三端唯一实现），本页不再自行拉取与拼装。

// 12.页面DOM加载完毕时初始化数据（仅首次挂载）
onMounted(async () => {
  restoreHomeQueryDraft()
  resetAssistantIntroduction()
  resetOpeningQuestions()
  if (isAuthenticated.value) chatQueue.startPolling()
  // 队列变化（入队/认领/跨端暂停）由服务端推送唤醒；4s 轮询降为兜底
  offRealtimeSignal = subscribeRealtimeSignal(({ signal }) => {
    if (signal === 'chat_queue' || signal === 'running_tasks') chatQueue.wakePolling()
  })
  // 「小钰小钰」唤醒：完整面板直接启动实时语音（与组件模式同一行为）。
  // 未登录时只聚焦输入框，避免用未鉴权的语音请求打服务端。
  const desktopBridge = (
    window as unknown as {
      yujianwoDesktop?: { onWake?: (cb: () => void) => () => void }
    }
  ).yujianwoDesktop
  offWake = desktopBridge?.onWake?.(() => {
    if (!isAuthenticated.value) {
      queryTextareaRef.value?.focus()
      Message.info(t('desktopDevice.wakeLoginRequired'))
      return
    }
    voiceMode.value = true
  }) || null

  if (isAuthenticated.value) {
    void loadMemoryPrivacyStatus()
    const handledNewConversation = await handleHomeNewConversationRequest()
    if (!handledNewConversation) {
      await initializeHomeAfterLogin()
    }
  } else {
    accountStore.clear()
    messages.value = []
  }
  await nextTick(() => {
    // 确保在视图更新完成后执行滚动操作
    scrollChatToBottom()
    collectHumanMessageElements()
    updateScrollToBottomButtonVisibility()
    updateScrollToBottomButtonHorizontalPosition()
    adjustQueryTextareaHeight()
  })

  if (typeof window !== 'undefined') {
    window.addEventListener('resize', handleViewportChange)
  }

  hasCompletedInitialHomeLoad.value = true
})

// 13.组件被 keep-alive 激活时的处理（从其他页面返回时）
onActivated(async () => {
  if (!isAuthenticated.value) {
    accountStore.clear()
    messages.value = []
    task_id.value = ''
    message_id.value = ''
    currentConversationName.value = ''
    resetAssistantIntroduction()
    resetOpeningQuestions()
  }

  if (isAuthenticated.value) {
    await handleHomeNewConversationRequest()
  }

  // 组件被激活时不重新调用意图识别接口
  // 只需要确保滚动位置正确即可
  nextTick(() => {
    scrollChatToBottom()
    collectHumanMessageElements()
    updateScrollToBottomButtonVisibility()
    updateScrollToBottomButtonHorizontalPosition()
    adjustQueryTextareaHeight()
  })

  if (typeof window !== 'undefined') {
    window.addEventListener('resize', handleViewportChange)
  }
})

// 14.组件被 keep-alive 停用时的处理（切换到其他页面时）
onDeactivated(() => {
  // 停止音频播放，避免切换页面后音频继续播放
  stopAudioStream()

  if (typeof window !== 'undefined') {
    window.removeEventListener('resize', handleViewportChange)
  }
})

onUnmounted(() => {
  clearInputBreathTimer()
  typingBreathing.value = false
  offRealtimeSignal?.()
  offRealtimeSignal = null
  offWake?.()
  offWake = null
  chatQueue.stopPolling()
  introductionAbortController.value?.abort()
  introductionAbortController.value = null
  stopAutoScrollObserver()
  stopAutoScrollTicker()
  stopAudioStream()

  if (typeof window !== 'undefined') {
    window.removeEventListener('resize', handleViewportChange)
  }
})
</script>

<template>
  <div
    ref="homePageRef"
    class="home-page relative flex h-full min-h-0 w-full flex-col overflow-hidden"
    @wheel="handleHomePageWheel"
  >
    <!-- AI 动态背景层 -->
    <div class="absolute inset-0 z-0 pointer-events-none">
      <AiDynamicBackground className="" intensity="high" :showParticles="true" :showGrid="true" />
    </div>

    <!-- 内容层 -->
    <!-- 右侧工作台已上提全局布局（views/layouts/components/WorkbenchDock.vue），
         所有页面共享同一作业面 -->
    <div class="relative z-10 flex h-full min-h-0 w-full flex-col overflow-hidden">
      <div
        v-if="getAssistantAgentMessagesWithPageLoading && messages.length === 0"
        class="flex-1 min-h-0 w-full max-w-[1530px] mx-auto px-4 sm:px-6 pt-6"
      >
        <chat-conversation-skeleton :pair-count="6" />
      </div>
      <!-- 历史对话列表。左侧多留 32/40px 作为「轮次导航轴线」的专用槽位：
           轴线贴内容卡左缘会被侧栏折叠把手压住，无法点击；右移后既不挡正文，
           也总在把手右侧（把手伸入内容卡约 13px）。 -->
      <div
        v-else-if="messages.length > 0"
        class="home-chat-thread relative flex-1 min-h-0 flex flex-col w-full max-w-[1530px] mx-auto pl-8 pr-4 sm:pl-10 sm:pr-6"
      >
        <div
          class="mb-4 flex min-h-[64px] items-center justify-between gap-3 rounded-2xl border border-border-c/60 bg-surface/60 px-4 py-3 backdrop-blur-md shadow-[var(--aicss-shadow-card)]"
        >
          <div class="hidden w-16 shrink-0 sm:block" aria-hidden="true"></div>
          <div class="min-w-0 flex-1 text-center">
            <div class="truncate text-base font-semibold text-text">
              {{
                getConversationNameLoading
                  ? t('home.conversation.loading')
                  : currentConversationName.trim() || t('home.conversation.empty')
              }}
            </div>
          </div>
          <div class="flex w-16 shrink-0 justify-end" />
        </div>
        <div
          ref="scroller"
          class="relative flex-1 min-h-0 overflow-y-auto scrollbar-w-none"
          @scroll="handleScroll"
          @wheel.passive="handleScrollerWheel"
        >
          <div
            v-for="item in messages.slice().reverse()"
            :key="item.render_id || item.id || item.created_at"
            class="flex flex-col gap-6 py-6"
          >
            <div data-human-message-anchor="true">
              <human-message
                :query="item.query"
                :image_urls="item.image_urls"
                :account="accountStore.account"
                :invoke_from="item.invoke_from"
              />
            </div>
            <ai-message
              :message_id="item.id"
              :conversation_id="item.conversation_id || ''"
              :invoke_from="item.invoke_from"
              :enable_text_to_speech="true"
              :agent_thoughts="item.agent_thoughts"
              :answer="item.answer"
              :answer_parts="item.answer_parts || []"
              :credits="resolveMessageCredits(item)"
              :artifacts="item.artifacts || []"
              :app="ASSISTANT_APP"
              :suggested_questions="
                item.suggested_questions && item.suggested_questions.length > 0
                  ? item.suggested_questions
                  : item.id === message_id
                    ? suggested_questions
                    : []
              "
              :loading="
                (item.id === message_id && assistantAgentChatLoading) ||
                (Boolean(externalRunStream.attachedMessageId.value) &&
                  item.id === externalRunStream.attachedMessageId.value)
              "
              :stopped="String(item.status || '') === 'stop' || Boolean(item.stopped)"
              :latency="item.latency"
              :total_token_count="item.total_token_count"
              :show_feedback="feedbackKeyOf(item) === latestFeedbackKey"
              :feedback="item.feedback || null"
              message_class="max-w-full"
              agent_thought_variant="inline"
              :agent_thought_default_visible="item.id === message_id && isStreamingResponse"
              :agent_thought_follow_latest="item.id === message_id && isStreamingResponse"
              :regenerable="
                messages[0]?.id === item.id && !assistantAgentChatLoading && !isStreamingResponse
              "
              @regenerate="handleRegenerateAnswer(item as unknown as Record<string, unknown>)"
              @select-suggested-question="handleSubmitQuestion"
            />
          </div>
          <div ref="bottomAnchorRef" class="w-full h-px"></div>

          <button
            v-if="showScrollToBottomButton"
            class="fixed bottom-28 z-40 w-11 h-11 rounded-full bg-surface/95 backdrop-blur-md border border-border-c/85 text-muted shadow-lg shadow-[var(--aicss-shadow-card)] hover:bg-surface transition-all duration-300 flex items-center justify-center"
            :style="
              scrollToBottomButtonCenterX !== null
                ? { left: `${scrollToBottomButtonCenterX}px`, transform: 'translateX(-50%)' }
                : { left: '50%', transform: 'translateX(-50%)' }
            "
            @click="scrollToBottomWithEasing"
            :title="t('home.messages.scrollToBottom')"
            :aria-label="t('home.messages.scrollToBottom')"
          >
            <icon-down class="text-lg" />
          </button>
        </div>
        <chat-turn-navigator
          :items="humanNavItems"
          :active-index="currentHumanMessageIndex"
          @jump="scrollToHumanMessageByIndex"
        />
      </div>
      <!-- 对话列表为空时展示的对话开场白 -->
      <div
        v-else
        ref="emptyStateScroller"
        class="home-chat-empty-state flex-1 min-h-0 flex flex-col w-full max-w-[1530px] mx-auto p-6 pt-8 gap-2 items-center justify-start overflow-y-auto scrollbar-w-none"
      >
        <div class="mb-9 w-full max-w-[600px]">
          <div class="text-[40px] font-bold text-text mt-[52px] mb-4">
            Hi，{{ userDisplayName }}
          </div>
          <div class="text-[30px] font-bold text-text mb-2">
            {{ t('home.hero.titlePrefix') }}
            <span class="text-brand-text">{{ t('home.hero.titleAccent') }}</span>
            {{ t('home.hero.titleSuffix') }}
          </div>
          <div class="text-base text-text">
            {{ t('home.hero.description') }}
          </div>
        </div>
        <!-- 开场AI对话消息 -->
        <div class="w-full">
          <ai-message
            message_id=""
            :audio_stream_id="HOME_INTRO_AUDIO_STREAM_ID"
            :enable_text_to_speech="true"
            :agent_thoughts="[]"
            :answer="assistantIntroduction"
            :app="ASSISTANT_APP"
            :loading="
              generateAssistantAgentIntroductionLoading && assistantIntroduction.trim() === ''
            "
            :latency="introductionLatency"
            :total_token_count="introductionTotalTokenCount"
            :show_agent_thought="false"
            :always_show_actions="true"
            :suggested_questions="opening_questions"
            message_class="max-w-full"
            @select-suggested-question="handleSubmitQuestion"
          />
        </div>
        <!-- 意图推荐：推荐 Agent / 推荐工具（后端按意图真实产出） -->
        <div
          v-if="recommendedAgents.length || recommendedTools.length"
          class="w-full max-w-[600px] flex flex-col gap-3 mt-1"
        >
          <div v-if="recommendedAgents.length" class="flex flex-col gap-2">
            <div class="text-xs font-semibold text-muted px-1">
              {{ t('home.recommend.agentsTitle') }}
            </div>
            <div class="flex flex-wrap gap-2">
              <button
                v-for="agent in recommendedAgents"
                :key="agent.agent_id"
                type="button"
                class="flex flex-col items-start gap-0.5 rounded-xl border border-border-c bg-surface/60 px-3 py-2 text-left transition hover:border-brand hover:bg-surface"
                @click="handleSelectRecommendedAgent(agent)"
              >
                <span class="text-sm font-medium text-text">{{ agent.name }}</span>
                <span v-if="agent.description" class="line-clamp-1 text-xs text-muted">
                  {{ agent.description }}
                </span>
              </button>
            </div>
          </div>
          <div v-if="recommendedTools.length" class="flex flex-col gap-2">
            <div class="text-xs font-semibold text-muted px-1">
              {{ t('home.recommend.toolsTitle') }}
            </div>
            <div class="flex flex-wrap gap-2">
              <span
                v-for="tool in recommendedTools"
                :key="`${tool.source_type}:${tool.provider_id}:${tool.tool_name}`"
                class="rounded-full border border-border-c bg-surface/60 px-3 py-1 text-xs text-muted"
                :title="tool.description"
              >
                {{ tool.name }}
              </span>
            </div>
          </div>
        </div>
      </div>
      <!-- 对话输入框 -->
      <div class="w-full flex flex-col shrink-0 pb-2 pt-2 gap-3">
        <div
          v-if="clarifyPrompt"
          class="w-full max-w-[600px] mx-auto px-2 sm:px-4 flex justify-center"
        >
          <ChatClarifyCard
            :prompt="clarifyPrompt"
            @select="handleSelectClarify"
            @custom="handleCustomClarify"
          />
        </div>
        <div
          v-if="memoryConfirmationPrompt"
          class="w-full max-w-[600px] mx-auto px-2 sm:px-4 flex justify-center"
        >
          <MemoryConfirmationCard
            :items="memoryConfirmationPrompt.items"
            :status="memoryConfirmationPrompt.status"
            :loading="memoryConfirmationLoading"
            :require-pin="memoryPrivacyEnabled"
            @allow="handleAllowMemoryConfirmation"
            @deny="handleDenyMemoryConfirmation"
          />
        </div>
        <div
          v-if="toolConfirmationPrompt"
          class="w-full max-w-[600px] mx-auto px-2 sm:px-4 flex justify-center"
        >
          <ToolConfirmationCard
            :prompt="toolConfirmationPrompt"
            @confirm="handleConfirmTool"
            @cancel="handleCancelTool"
            @dismiss="handleDismissToolConfirmation"
          />
        </div>
        <div
          v-if="scheduleSuggestion"
          class="w-full max-w-[600px] mx-auto px-2 sm:px-4 flex justify-center"
        >
          <ScheduleSuggestionCard
            :suggestion="scheduleSuggestion"
            @dismiss="handleDismissScheduleSuggestion"
          />
        </div>
        <!-- 会话累计消耗：实时事件在流式期间可见；刷新/切换会话后由服务端回显
             （sessionCredits>0），不能只看 billingEvents（2026-10-08 反馈：刷新后卡片消失）。 -->
        <div
          v-if="billingEvents.length > 0 || sessionCredits > 0"
          class="w-full max-w-[600px] mx-auto px-2 sm:px-4 flex justify-center"
        >
          <BillingUsageIndicator :events="billingEvents" :session-total="sessionCredits" />
        </div>
        <div class="w-full max-w-[1530px] mx-auto px-2 sm:px-4">
          <div class="mb-2 flex items-center justify-end">
            <ExecutionLocationChip
              :scope="executionScope"
              :device-id="executionDeviceId"
              :disabled="assistantAgentChatLoading"
              @select="handleExecutionLocationSelect"
            />
          </div>
          <TaskDock
            v-if="selectedConversationId"
            :conversation-id="selectedConversationId"
          />
          <RunFailureBanner
            v-if="runFailureHint"
            :hint="runFailureHint"
            :busy="assistantAgentChatLoading"
            @resume="handleResumeFailedRun"
            @dismiss="runFailureHint = ''"
          />
          <div class="pb-2">
            <chat-composer
              v-if="!voiceMode"
              v-model="query"
              draft-key="home"
              :textarea-ref-setter="setQueryTextareaRef"
              :file-input-ref-setter="setFileInputRef"
              :image-urls="image_urls"
              :audio-urls="audio_urls"
              :audio-upload-loading="audioUploadFileLoading"
              :video-urls="video_urls"
              :document-names="document_names"
              :video-upload-loading="videoUploadFileLoading"
              :show-image-previews="true"
              :show-upload-button="true"
              :show-voice-button="!voiceMode"
              :voice-modes="['interactive', 'transcribe']"
              :clear-disabled="deleteAssistantAgentConversationLoading || messages.length === 0"
              :clear-loading="deleteAssistantAgentConversationLoading"
              :upload-loading="uploadFileLoading"
              :submit-loading="isCurrentConversationStreaming"
              :streaming="isCurrentConversationStreaming && activeStreamRequestId !== 0"
              :stopping="stopRequestPending"
              :audio-to-text-loading="audioToTextLoading"
              :is-recording="isRecording"
              :is-input-breathing="isInputBreathing"
              :allow-submit-while-streaming="true"
              :queued-messages="chatQueueItems"
              :queue-paused="chatQueuePaused"
              :queue-claiming="chatQueueClaiming"
              :queue-active="Boolean(chatQueueActiveRunId)"
              :queued-active-query="chatQueueActiveQuery"
              :clear-title="t('home.messages.clearConversation')"
              :placeholder="t('home.messages.sendPlaceholder')"
              @stop="() => handleStop()"
              @remove-queued="chatQueue.remove"
              @resume-queue="chatQueue.resume"
              @clear="handleClearConversation"
              @upload="handleTriggerFileInput"
              @file-change="handleAttachmentFileChange"
              @input="() => handleQueryInput()"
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
                  document_keys.splice(index, 1)
                  document_names.splice(index, 1)
                }
              "
              @start-record="handleStartRecord"
              @stop-record="handleStopRecord"
              @voice-interactive="voiceMode = true"
              @submit="handleSubmit"
            />
            <RealtimeVoiceDock
              v-else
              v-model:active="voiceMode"
              @error="handleVoiceError"
              @turn-start="handleVoiceTurnStart"
              @stream-event="handleVoiceStreamEvent"
              @turn-complete="handleVoiceTurnComplete"
            />
            <ChatSubmitChoiceModal
              :visible="chatQueueChoiceVisible"
              @queue="handleQueueChoice"
              @interrupt="handleQueueInterrupt"
            />
          </div>
        </div>

        <!-- 底部提示 -->
        <div class="w-full max-w-[860px] mx-auto px-2 sm:px-4">
          <div
            class="flex flex-wrap items-center justify-center gap-x-2 gap-y-1 text-xs text-subtle pb-2 px-2 min-w-0"
          >
            <span class="whitespace-nowrap">{{ t('home.messages.disclaimer') }}</span>
            <span class="whitespace-nowrap">© 2026 钰见我</span>
            <!-- 备案号：ICP 在前、公安在后同一行；空间不足时整体换行，不拆成上下两行 -->
            <site-filing-footer variant="inline" class="shrink-0" />
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.home-page {
  background: var(--aicss-bg);
}

/* 右侧工作台布局（坞容器 / 浮标 / 主内容让位）已上提 DefaultLayout，
   见 views/layouts/components/WorkbenchDock.vue 与 .layout-main */
</style>
