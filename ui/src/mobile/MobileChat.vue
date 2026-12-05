<template>
  <div class="m-chat">
    <header class="m-chat__head">
      <button
        type="button"
        class="m2-back"
        :aria-label="t('mobile.chat.back')"
        @click="goBack"
      >
        <icon-left />
      </button>
      <span class="m-chat__title">{{ chatTitle || t('mobile.chat.untitled') }}</span>
      <button
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.chat.newChat')"
        @click="pickerVisible = true"
      >
        <icon-plus />
      </button>
    </header>

    <div class="m-chat__meta">
      <span class="m-chat__place">
        <icon-computer v-if="deviceId" />
        <icon-message v-else />
        {{ placeLabel }}
      </span>
      <span v-if="deviceId && !deviceOnline" class="m-chat__offline">{{ t('mobile.devices.offline') }}</span>
      <span v-if="busy" class="m-chat__running">{{ t('mobile.chat.statusRunning') }}</span>
    </div>

    <div ref="streamEl" class="m-chat__stream">
      <p v-if="historyLoading" class="m-chat__state">{{ t('mobile.common.loading') }}</p>

      <div
        v-for="item in displayMessages"
        :key="item.render_id || item.id"
        class="m-chat__turn"
      >
        <human-message
          v-if="item.query"
          :query="item.query"
          :image_urls="item.image_urls || []"
          :account="accountStore.account"
          :invoke_from="item.invoke_from"
        />
        <ai-message
          :app="ASSISTANT_APP"
          :message_id="item.id"
          :conversation_id="item.conversation_id || conversationId || ''"
          :invoke_from="item.invoke_from"
          :agent_thoughts="item.agent_thoughts || []"
          :answer="item.answer || ''"
          :answer_parts="item.answer_parts || []"
          :credits="typeof item.credits === 'number' ? item.credits : -1"
          :artifacts="item.artifacts || []"
          :latency="item.latency || 0"
          :total_token_count="item.total_token_count || 0"
          :loading="
            Boolean(item.loading) ||
            (Boolean(externalRunStream.attachedMessageId.value) &&
              String(item.id) === externalRunStream.attachedMessageId.value)
          "
          :stopped="String(item.status || '') === 'stop' || Boolean(item.stopped)"
          :show_feedback="feedbackKeyOf(item) === latestFeedbackKey"
          :feedback="item.feedback || null"
          agent_thought_variant="inline"
          :agent_thought_default_visible="false"
          :artifact_preview="openArtifactPreview"
          progress-drawer-width="100vw"
          message_class=""
          @select-suggested-question="onSuggestedQuestion"
        />
      </div>

      <div v-if="!displayMessages.length && !historyLoading" class="m-chat__empty">
        <icon-message class="m-chat__empty-icon" />
        <p>{{ t('mobile.chat.empty') }}</p>
        <p class="m-chat__empty-hint">{{ t('mobile.chat.emptyHintSimple') }}</p>
      </div>
    </div>

    <!-- 机密记忆确认 / 模糊提问澄清（2026-12-05 前端审计补）：
         这两个 prompt 三端共用解析（chat-stream），此前只有 PC 渲染卡片，
         移动端用户命中机密记忆时只能"不允许"，记忆永不注入。 -->
    <div v-if="memoryConfirmationPrompt" class="m-chat__prompt">
      <MemoryConfirmationCard
        :items="memoryConfirmationPrompt.items"
        :status="memoryConfirmationPrompt.status"
        :loading="memoryConfirmationLoading"
        @allow="handleAllowMemoryConfirmation"
        @deny="handleDenyMemoryConfirmation"
      />
    </div>
    <div v-if="clarifyPrompt" class="m-chat__prompt">
      <ChatClarifyCard
        :prompt="clarifyPrompt as never"
        @select="handleSelectClarify"
        @custom="handleCustomClarify"
      />
    </div>

    <div class="m-chat__composer">
      <ChatComposer
        v-model="query"
        draft-key="mobile-chat"
        :placeholder="t('mobile.chat.placeholder')"
        :streaming="busy"
        :show-clear-button="false"
        :image-urls="imageUrls"
        :audio-urls="audioUrls"
        :audio-upload-loading="audioUploadFileLoading"
        :video-urls="videoUrls"
        :document-names="documentNames"
        :video-upload-loading="videoUploadFileLoading"
        :file-input-ref-setter="setFileInputRef"
        :show-image-previews="true"
        :upload-loading="uploadFileLoading"
        :upload-disabled="!canImageInput"
        :upload-disabled-title="t('chat.composer.uploadDisabled')"
        :audio-to-text-loading="audioToTextLoading"
        :is-recording="isRecording"
        :allow-submit-while-streaming="true"
        :queued-messages="chatQueueItems"
        :queue-paused="chatQueuePaused"
        :queue-claiming="chatQueueClaiming"
        :queue-active="Boolean(chatQueueActiveRunId)"
        :queued-active-query="chatQueueActiveQuery"
        size="default"
        @submit="send"
        @stop="() => stop()"
        @remove-queued="chatQueue.remove"
        @resume-queue="chatQueue.resume"
        @upload="triggerFileInput"
        @file-change="onAttachmentChange"
        @remove-image="removeImage"
        @remove-audio="(index) => audioUrls.splice(index, 1)"
        @remove-video="(index) => videoUrls.splice(index, 1)"
        @remove-document="removeDocument"
        @start-record="startRecord"
        @stop-record="stopRecord"
      />
      <ChatSubmitChoiceModal
        :visible="chatQueueChoiceVisible"
        @queue="handleQueueChoice"
        @interrupt="handleQueueInterrupt"
      />
      <!-- 唯一附件入口：不限类型，按扩展名分流（与桌面端一致） -->
      <input ref="fileInput" type="file" multiple class="m-hidden" @change="onAttachmentChange" />
    </div>

    <MobilePlacePicker v-model:visible="pickerVisible" @select="onPickPlace" />
    <MobileArtifactPreview
      v-model:visible="artifactPreviewVisible"
      :artifact="artifactPreview"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端消息流页（`/m/session/:id`；`new` = 空白新会话）。
 *
 * 列表页（对话标签）负责选择会话与展示位置标识；本页只负责该会话的消息流：
 * 历史加载与流式处理全部复用共享实现（useGetConversationMessagesWithPage /
 * applyChatStreamEvent / useStopAssistantAgentChat），与桌面 HomeView 同源。
 *
 * `?device_id=` 既用于**新建会话**绑定位置，也用于打开已有会话时保持/展示其执行位置；
 * 缺失表示不改动已有绑定，空串=解绑（后端缺省语义）。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import AudioRecorder from 'js-audio-recorder'
import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'
import { subscribeRealtimeSignal } from '@/shared/services/realtime-signal'
import { useAccountStore } from '@/shared/stores/account'
import { QueueEvent } from '@/shared/config'
import { ASSISTANT_APP } from '@/shared/config/brand'
import AiMessage from '@/shared/components/AiMessage.vue'
import HumanMessage from '@/shared/components/HumanMessage.vue'
import ChatComposer from '@/shared/components/ChatComposer.vue'
import ChatSubmitChoiceModal from '@/shared/components/ChatSubmitChoiceModal.vue'
import {
  useAssistantAgentChat,
  useGetAssistantAgentCapabilities,
  useStopAssistantAgentChat,
} from '@/shared/hooks/use-assistant-agent'
import { useChatQueue } from '@/shared/hooks/use-chat-queue'
import { useExternalRunStream } from '@/shared/hooks/use-external-run-stream'
import type { ChatQueueItem } from '@/shared/services/chat-queue'
import {
  forceStopChatRun,
  getChatRunStatus,
  stopChatRun,
} from '@/shared/services/assistant-agent'
import { probeConversationActiveRun } from '@/shared/utils/active-run'
import { waitForIdleOrTimeout } from '@/shared/utils/wait-for-idle'
// 机密记忆确认 / 模糊提问澄清（2026-12-05 前端审计补）：
// 卡片组件本来就在 `shared/components`（跨端可复用），只是移动端没接。
// 此前移动端用户命中机密记忆时**没有卡片可点**，只能"不允许"，
// 记忆永远注入不了。
import MemoryConfirmationCard from '@/shared/components/MemoryConfirmationCard.vue'
import ChatClarifyCard from '@/shared/components/chat/ChatClarifyCard.vue'
import {
  cancelMemoryConfirmation,
  confirmMemoryConfirmation,
} from '@/user/services/memory-confirmation'
import { connectRunStream, isSyntheticFrame } from '@/shared/utils/run-stream'
import { useGetConversationMessagesWithPage } from '@/shared/hooks/use-conversation'
import { useAudioToText, waitForRef } from '@/shared/hooks/use-audio'
import { uploadAudio, uploadDocument, uploadImage, uploadVideo } from '@/shared/services/upload-file'
import {
  ATTACHMENT_CHUNKED_THRESHOLD,
  ATTACHMENT_MAX_BYTES,
  attachmentExtension,
  checkAttachment,
  classifyFiles,
} from '@/shared/hooks/use-chat-attachment-upload'
import { uploadAttachmentChunked } from '@/shared/services/chunked-upload'
import { getConversationName, getConversationPlacements } from '@/shared/services/conversation'
import MobileArtifactPreview, { type MobileArtifact } from './MobileArtifactPreview.vue'
import MobilePlacePicker from './MobilePlacePicker.vue'
import {
  applyChatStreamEvent,
  createChatRenderId,
  type StreamState,
} from '@/shared/views/chat-stream'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const accountStore = useAccountStore()

const { loading: chatLoading, handleAssistantAgentChat } = useAssistantAgentChat()
const { handleStopAssistantAgentChat } = useStopAssistantAgentChat()
const { loading: historyLoading, messages, loadConversationMessagesWithPage } =
  useGetConversationMessagesWithPage()

const query = ref('')
const streamEl = ref<HTMLElement | null>(null)
const conversationId = ref('')
const taskId = ref('')
const chatTitle = ref('')

// 对话排队：与桌面共用服务端队列（跨设备可见可管理）。
const chatQueue = useChatQueue({
  scope: 'mobile',
  // 小钰 run 化入口：下一条由服务端派发，本端只负责展示/接管
  enableClientDispatch: false,
  pollIntervalMs: 2000,
  getConversationId: () => conversationId.value,
  isRunning: () => busy.value,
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
// 图片附件状态（上传由统一入口 onAttachmentChange 分流处理，见下方附件区）
const imageUrls = ref<string[]>([])
const uploadFileLoading = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
// 附件触发：直接用 input.click()（统一分流在 onAttachmentChange 里做）
const triggerFileInput = () => fileInput.value?.click()
const audioUrls = ref<string[]>([])
const audioUploadFileLoading = ref(false)
const videoUrls = ref<string[]>([])
const videoUploadFileLoading = ref(false)
// 文档附件（upload_file key + 显示名）
const documentKeys = ref<string[]>([])
const documentNames = ref<string[]>([])
const documentUploadLoading = ref(false)
const setFileInputRef = (element: HTMLInputElement | null) => {
  fileInput.value = element
}
// 语音输入：录音库与桌面端一致（WAV → /audio/audio-to-text）
const { loading: audioToTextLoading, text: audioText, handleAudioToText } = useAudioToText()
const isRecording = ref(false)
type RecorderLike = {
  start: () => Promise<unknown>
  stop: () => Promise<unknown> | void
  getWAVBlob: () => Blob
}
let recorder: RecorderLike | null = null

// 执行位置：仅作为展示（真正的绑定由请求参数 device_id 决定）
const deviceId = computed(() => String(route.query.device_id || '').trim())
const deviceName = ref('')
const deviceOnline = ref(true)
const placeLabel = computed(() =>
  deviceId.value
    ? t('mobile.chat.placeDevice', {
        name: deviceName.value || t('mobile.place.unknownDevice'),
      })
    : t('mobile.chat.placeCloud'),
)

// 图片输入能力：模型不支持时禁用上传，避免上传后才在服务端报错
const { capabilities, loadAssistantAgentCapabilities } = useGetAssistantAgentCapabilities()
const canImageInput = computed(() => capabilities.value?.image_input?.enabled === true)

// 产物预览：移动端不挂桌面工作台，改用本页弹窗（否则 AiMessage 的「预览」是空转）
const artifactPreview = ref<MobileArtifact | null>(null)
const artifactPreviewVisible = ref(false)

// 当前轮次的 SSE 中止器：用户点停止时同时中止订阅（任务本身由 run stop 取消）
let activeStreamAbortController: AbortController | null = null

// 机密记忆确认 / 模糊提问澄清卡片的状态（2026-12-05 前端审计补）。
// 这两个 prompt 由 `applyChatStreamEvent` 写进 streamState，此前移动端
// **从不取出渲染** → 用户命中机密记忆时没有卡片可点，只能"不允许"。
const memoryConfirmationPrompt = ref<{
  confirmation_id: string
  items: Array<Record<string, unknown>>
  count: number
  status: string
} | null>(null)
const memoryConfirmationLoading = ref(false)
const clarifyPrompt = ref<{
  reason: string
  options: Array<Record<string, unknown>>
} | null>(null)
// 「允许读取」后要重发的那一问（与 PC 同语义：卡片只出现在追问链路里）
const pendingClarifyQuery = ref('')

// 任务化对话：SSE 断开后任务仍在跑，用 run_id 轮询状态并回填结果
const runId = ref('')
const runPolling = ref(false)
const busy = computed(
  () => chatLoading.value || runPolling.value || Boolean(chatQueueActiveRunId.value),
)
let runPoller: ReturnType<typeof createAdaptivePolling> | null = null
let offRealtimeSignal: (() => void) | null = null
let runPollStartedAt = 0
let activeStreamingMessage: { answer: string; loading?: boolean } | null = null
let userStopped = false
const RUN_POLL_INTERVAL_MS = 2000
const RUN_POLL_MAX_MS = 30 * 60 * 1000

type DisplayMessage = {
  id: string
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
  conversation_id?: string
  status?: string
  stopped?: boolean
  feedback?: { score?: number | null; comment?: string; reason?: string } | null
  created_at?: number | string
}

const displayMessages = computed(() =>
  (messages.value as unknown as DisplayMessage[]).slice().reverse(),
)

// 评价卡片只保留最新一条（与首页同口径：消息可能没有 id，用 render_id/created_at 兜底）
const feedbackKeyOf = (item: DisplayMessage) =>
  String(item?.render_id || item?.id || item?.created_at || '')
const latestFeedbackKey = computed(() => {
  const first = messages.value[0] as unknown as DisplayMessage | undefined
  if (!first || !first.answer) return ''
  return feedbackKeyOf(first)
})

const scrollToBottom = async () => {
  await nextTick()
  const el = streamEl.value
  if (el) el.scrollTop = el.scrollHeight
}

watch(messages, scrollToBottom, { deep: true, flush: 'post' })

const loadConversationName = async (id: string) => {
  try {
    const resp = (await getConversationName(id)) as unknown as { data?: { name?: string } }
    chatTitle.value = resp?.data?.name || ''
  } catch {
    chatTitle.value = ''
  }
}

/** 按路由参数打开会话：`new` = 空白流；其余 = 加载该会话历史。 */
const openSession = async () => {
  const param = String(route.params.id || '').trim()
  // 首轮由服务端建会话后我们会 router.replace 到真实 id；这里不能把它当成
  // “切换到另一个会话”，否则会把正在流式的这一轮清空。
  if (param && param !== 'new' && param === conversationId.value) return

  activeStreamAbortController?.abort()
  activeStreamAbortController = null
  userStopped = true
  stopRunPolling()
  runId.value = ''
  activeStreamingMessage = null
  messages.value = []
  taskId.value = ''
  imageUrls.value = []
  if (!param || param === 'new') {
    conversationId.value = ''
    chatTitle.value = ''
    return
  }
  conversationId.value = param
  await loadConversationName(param)
  await loadConversationMessagesWithPage(param, true)
  await externalRunStream.refreshProbe()
  await scrollToBottom()
}

const stopRunPolling = () => {
  runPoller?.stop()
  runPoller = null
  runPolling.value = false
}

const syncRunConversation = (nextId: string) => {
  const next = String(nextId || '').trim()
  if (!next || next === conversationId.value) return
  conversationId.value = next
  void router.replace({ path: `/m/session/${next}`, query: route.query })
  void loadConversationName(next)
}

const pollRunOnce = async () => {
  if (!runId.value) {
    stopRunPolling()
    return
  }
  let status
  try {
    status = (await getChatRunStatus(runId.value)).data
  } catch {
    return
  }
  if (!status) return

  if (status.conversation_id) syncRunConversation(status.conversation_id)
  if (status.answer_preview && activeStreamingMessage) {
    activeStreamingMessage.answer = status.answer_preview
    activeStreamingMessage.loading = true
    void scrollToBottom()
  }

  if (['completed', 'failed', 'cancelled'].includes(status.status)) {
    stopRunPolling()
    if (activeStreamingMessage) activeStreamingMessage.loading = false
    if (status.conversation_id) {
      try {
        await loadConversationMessagesWithPage(status.conversation_id, true)
      } catch {
        /* 保留已展示的预览；下次进入会话会重新加载 */
      }
    }
    if (status.status === 'failed' && status.error) {
      Message.error(status.error)
    }
    activeStreamingMessage = null
    runId.value = ''
    // 轮询到终态才算本轮结束：正常完成触发下一条排队消息；用户停止不自动续跑。
    chatQueue.notifyRoundFinished({ stoppedByUser: userStopped })
  }
}

const startRunPolling = () => {
  if (!runId.value) return
  if (runPolling.value) return
  runPolling.value = true
  runPollStartedAt = Date.now()
  runPoller?.stop()
  // 运行期间仍需要近实时进度：2s 起，连续无变化退到 5s；锁屏/切后台自动暂停，
  // 回前台立即补一次（不再依赖固定 setInterval 空转）。
  runPoller = createAdaptivePolling({
    run: async () => {
      if (Date.now() - runPollStartedAt > RUN_POLL_MAX_MS) {
        stopRunPolling()
        if (activeStreamingMessage) activeStreamingMessage.loading = false
        Message.error(t('mobile.chat.runTimeout'))
        return false
      }
      await pollRunOnce()
      return true
    },
    activeMs: RUN_POLL_INTERVAL_MS,
    idleMs: 5000,
    idleAfter: 6,
  })
  runPoller.start()
}

/** 发送（流式处理与桌面同源：applyChatStreamEvent）。 */
const send = async () => {
  const text = query.value.trim()
  if (!text && imageUrls.value.length === 0) return
  // 记住这一问：机密记忆确认卡「允许」后要重发它（授权后同一批记忆才注入）。
  // 在 send 入口统一记录，覆盖手动输入与澄清卡回填两种来源。
  if (text) pendingClarifyQuery.value = text
  if (busy.value) {
    // 运行中提交：不直接丢弃，弹「立即发送（打断）/ 排队等待」。
    chatQueue.openChoice({ query: text, imageUrls: [...imageUrls.value] })
    return
  }
  const sendingImages = [...imageUrls.value]
  // 音频/视频/文档同样先快照：此前只把 image_urls 发给后端，
  // 音视频上传成功后从未到过服务端（2026-12-04 修断链）
  const sendingAttachments = {
    audio_urls: [...audioUrls.value],
    video_urls: [...videoUrls.value],
    file_urls: [...documentKeys.value],
  }
  userStopped = false
  runId.value = ''
  stopRunPolling()

  const streaming = {
    id: '',
    conversation_id: conversationId.value,
    query: text,
    image_urls: sendingImages,
    audio_urls: sendingAttachments.audio_urls,
    video_urls: sendingAttachments.video_urls,
    answer: '',
    answer_parts: [] as unknown[],
    artifacts: [] as unknown[],
    agent_thoughts: [],
    latency: 0,
    total_token_count: 0,
    loading: true,
    render_id: createChatRenderId('mobile-chat'),
  } as unknown as Record<string, unknown> & { answer: string; agent_thoughts: unknown[] }
  // ⚠️ 必须用**数组里的那个元素**（Vue 包出来的 Proxy），不能留 `streaming` 原始对象。
  // Vue 3 的响应式只拦截经 Proxy 的写入：`messages.value = [streaming]` 之后，
  // 数组元素是 Proxy，而 SSE 帧若改原始对象，界面不会更新 —— 表现是「正文和
  // 工具进度不逐字出现，只在队列轮询/loading 结束时整块跳变」。
  // 同一文件的 run 接管路径（下方 `messages.value[0] ?? placeholder`）已有此注释，
  // 手动发送路径此前漏了（2026-12-05 审计）。
  messages.value = [streaming as never, ...(messages.value as never[])]
  const reactiveStreamingMessage = messages.value[0] as unknown as {
    answer: string
    loading?: boolean
  }
  activeStreamingMessage = reactiveStreamingMessage
  query.value = ''
  imageUrls.value = []
  // 附件同样清空（此前移动端提交后不清空，会导致下一轮重复带上同一批附件）
  audioUrls.value = []
  videoUrls.value = []
  documentKeys.value = []
  documentNames.value = []
  taskId.value = ''
  await scrollToBottom()

  let streamState: StreamState = {
    position: 0,
    message_id: '',
    task_id: '',
    conversation_id: conversationId.value,
    billingEvents: [],
  }
  const startedAt = Date.now()
  const controller = new AbortController()
  activeStreamAbortController = controller
  let sawAgentEnd = false
  // 已消费的原始帧数：SSE 断开后用 after=该值断点续传（合成引导帧不计）
  let consumedFrames = 0

  const handleStreamEvent = (eventResponse: Record<string, unknown>) => {
        if (!isSyntheticFrame(eventResponse)) consumedFrames += 1
        // run 引导帧是 ping 事件，data 里带 run_id；所有事件都检查一次，
        // 兼容重连时服务端在后续帧里补发 run_id 的情况。
        const eventData = eventResponse.data as { run_id?: string } | undefined
        if (eventData?.run_id) runId.value = String(eventData.run_id)
        const result = applyChatStreamEvent(
          // 必须传 Proxy（数组元素），不能传 `streaming` 原始对象——
          // 否则帧收到了但界面永不更新（Vue 3 只拦截经 Proxy 的写入）。
          (messages.value[0] ?? reactiveStreamingMessage) as never,
          eventResponse as never,
          streamState,
        )
        streamState = result.state

        // 机密记忆确认 / 模糊提问澄清（2026-12-05 前端审计补）：
        // `applyChatStreamEvent` 已把这两个 prompt 写进 state，三端共用解析，
        // 但此前只有 PC 取出来渲染。移动端在这里取出并交给模板。
        if (streamState.memoryConfirmationPrompt) {
          memoryConfirmationPrompt.value = streamState.memoryConfirmationPrompt as never
        }
        if (streamState.clarifyPrompt) {
          clarifyPrompt.value = streamState.clarifyPrompt as never
        }

        if (streamState.task_id && !taskId.value) taskId.value = streamState.task_id

        // 首轮由服务端建会话：同步路由与标题，便于刷新/分享
        if (
          streamState.conversation_id &&
          streamState.conversation_id !== conversationId.value
        ) {
          syncRunConversation(streamState.conversation_id)
        }

        if (String(eventResponse?.event || '') === QueueEvent.agentEnd) {
          sawAgentEnd = true
          streaming.loading = false
          streaming.latency = Math.round((Date.now() - startedAt) / 100) / 10
        }
  }

  try {
    await handleAssistantAgentChat(
      text,
      sendingImages,
      conversationId.value,
      handleStreamEvent,
      controller.signal,
      undefined,
      !conversationId.value,
      sendingAttachments,
    )
  } catch {
    streaming.loading = false
  } finally {
    if (activeStreamAbortController === controller) {
      activeStreamAbortController = null
    }
    streaming.loading = false
    if (!sawAgentEnd && !userStopped && runId.value) {
      // SSE 断开但 run 已创建：优先按游标断点续传；不可用再退回轮询终态。
      const resumed = await connectRunStream({
        runId: runId.value,
        after: consumedFrames,
        signal: controller.signal,
        onEvent: handleStreamEvent,
        onCursor: (cursor) => {
          consumedFrames = cursor
        },
      })
      if (resumed.reason === 'finished') {
        activeStreamingMessage = null
        runId.value = ''
        if (conversationId.value) {
          try {
            await loadConversationMessagesWithPage(conversationId.value, true)
          } catch {
            /* 保留已展示内容 */
          }
        }
      } else if (resumed.reason !== 'aborted') {
        startRunPolling()
      }
    } else {
      activeStreamingMessage = null
      if (sawAgentEnd) runId.value = ''
      // 本轮已收口（正常结束/停止）：交给队列驱动下一条。
      chatQueue.notifyRoundFinished({ stoppedByUser: userStopped })
    }
  }
}

// ── 机密记忆确认（2026-12-05 前端审计补）────────────────────────────
// 后端在召回命中机密记忆时下发 `memory_confirmation_required`，用户授权后
// 同一批记忆才会注入。此前移动端没有卡片 → 只能"不允许"，记忆永不注入。
const handleAllowMemoryConfirmation = async () => {
  const prompt = memoryConfirmationPrompt.value
  if (!prompt) return
  memoryConfirmationLoading.value = true
  try {
    await confirmMemoryConfirmation(prompt.confirmation_id)
    memoryConfirmationPrompt.value = { ...prompt, status: 'confirmed' } as never
    // 授权后需要**重发原问题**让后端带着已授权的记忆重跑。
    // 移动端把待重发的提问存在 `pendingClarifyQuery`（在 send 里写入）。
    const retry = pendingClarifyQuery.value.trim()
    if (retry) {
      query.value = retry
      await send()
    } else {
      // 极少数情况（如刷新后卡片仍在但原提问已丢）：提示用户重问一次
      memoryConfirmationPrompt.value = null
      Message.success(t('memoryConfirmation.allowed'))
    }
  } catch {
    Message.error(t('common.request.requestFailed'))
  } finally {
    memoryConfirmationLoading.value = false
    // 重发结束收起已允许态卡片；若新轮次又命中，卡片会以新的 pending 出现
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
    Message.warning(t('memoryConfirmation.expired'))
  } finally {
    memoryConfirmationLoading.value = false
    memoryConfirmationPrompt.value = null
  }
}

// 模糊提问澄清：选中候选 → 作为新提问发出（与 PC 同语义）
const handleSelectClarify = async (option: Record<string, unknown>) => {
  const text = String(option?.query ?? option?.label ?? option?.text ?? '').trim()
  clarifyPrompt.value = null
  if (!text) return
  query.value = text
  await send()
}

const handleCustomClarify = async (text: string) => {
  clarifyPrompt.value = null
  const value = String(text || '').trim()
  if (!value) return
  query.value = value
  await send()
}

const stop = async (options: { pauseQueue?: boolean } = {}) => {
  const pauseQueue = options.pauseQueue !== false
  userStopped = true
  if (pauseQueue) void chatQueue.pause()
  activeStreamAbortController?.abort()
  activeStreamAbortController = null
  if (activeStreamingMessage) activeStreamingMessage.loading = false
  // 本轮流优先；没有本端流时停止服务端派发的外部 run
  const targetRunId = runId.value || String(chatQueueActiveRunId.value || '')
  if (targetRunId) {
    const stoppingRunId = targetRunId
    try {
      await stopChatRun(stoppingRunId, { pauseQueue })
    } catch {
      // 任务可能刚好自然结束；run 状态查询会给出终态
    }
    // 保留 runId 与轮询：后端落库完成后终态才到，届时 pollRunOnce 再重拉历史，
    // 避免在这里立即清空/重载导致「停止后内容消失」。轮询已在跑则直接复用。
    if (runId.value === stoppingRunId) startRunPolling()
    return
  }
  activeStreamingMessage = null
  if (!taskId.value) return
  try {
    await handleStopAssistantAgentChat(taskId.value)
  } catch {
    // 任务可能已经自然结束（404），中止 SSE 已达成停止展示的目的
  }
}

/**
 * 返回上一页（按真实来路，不在会话↔列表间打转）。
 *
 * ## 修的是什么（2026-12-06 用户实测）
 *
 * 此前硬编码 `router.push({ path: '/m/chat' })`：
 * 用户从 `/m/home`（或 `/m/approvals`、`/m/mine`）进会话 → 返回被送到
 * `/m/chat`（会话列表）→ 点回同一会话 → 返回又回列表 → **无限打转**，
 * 永远回不到原始上层页面。
 *
 * ## 判断依据用 `history.state.back` 而不是 `history.length`
 *
 * `history.length` 是**浏览器全局**历史长度：从地址栏直接打开
 * `/m/session/xxx` 时也可能是 2+（标签页自身 + 上一站点），
 * 会误判「有站内历史」→ 调 `router.back()` 把用户送出站外。
 *
 * `history.state.back` 由 vue-router 维护，只在**站内**导航时被设置为
 * 上一条路由的完整路径；直接打开页面时为 `null`。
 *
 * ## 兜底目标 `/m/home`（不是 `/m/chat`）
 *
 * 深链直达会话时（推送通知点进来）「返回」的语义是回极简首屏，
 * 而不是会话列表——列表本身要从首屏的胶囊进入。
 */
const goBack = () => {
  const back = (window.history.state as { back?: string | null } | null)?.back
  if (back) {
    router.back()
    return
  }
  void router.replace('/m/home')
}

/* ---------------- 对话排队（与桌面同源） ---------------- */

/**
 * 首屏把待发消息经 `?draft=` 带进对话页：消费一次后立即从 query 移除，
 * 避免刷新/返回时重复发送。进入新会话（/m/session/new）时同样适用。
 */
const consumeDraft = () => {
  const raw = String(route.query.draft || '').trim()
  if (!raw) return
  let text = raw
  try {
    text = decodeURIComponent(raw)
  } catch {
    /* 非法编码时保留原值 */
  }
  const nextQuery = { ...route.query }
  delete nextQuery.draft
  void router.replace({ path: route.path, query: nextQuery })
  query.value = text
  void send()
}

const sendQueuedMessage = (item: ChatQueueItem): boolean => {
  if (busy.value) return false
  query.value = item.query
  imageUrls.value = [...(item.image_urls || [])]
  void send().catch(() => {})
  return true
}

const handleQueueChoice = async () => {
  const ok = await chatQueue.chooseQueue()
  if (!ok) return
  query.value = ''
  imageUrls.value = []
  Message.success(t('chat.queue.enqueued'))
}

const handleQueueInterrupt = async () => {
  const pending = chatQueue.consumePending()
  if (!pending) return
  query.value = pending.query
  imageUrls.value = [...(pending.imageUrls || [])]
  await stop()
  const idle = await waitForIdleOrTimeout(() => busy.value, 8000)
  if (!idle) {
    // 收口超时：本地强制复位，保证新消息立即发出（后端已收到停止标记）
    if (runId.value) {
      try {
        await forceStopChatRun(runId.value, { pauseQueue: false })
      } catch {
        // 后台可能已自然结束
      }
    }
    stopRunPolling()
    activeStreamingMessage = null
    runId.value = ''
  }
  await chatQueue.resume()
  await send()
}

// 服务端派发的排队任务：逐字接管（与手动发送同一套事件处理）。
let externalRunConversationId = ''

// 进入会话时恢复「进行中的 run」：探测逻辑收敛在 useExternalRunStream 的
// probeActiveRun 选项里（历史加载完成后调用 refreshProbe，避免占位被历史覆盖）。
const externalRunStream = useExternalRunStream({
  getConversationId: () => conversationId.value,
  isOwnStreaming: () => chatLoading.value || runPolling.value,
  activeRunId: chatQueueActiveRunId,
  activeMessageId: chatQueueActiveMessageId,
  probeActiveRun: probeConversationActiveRun,
  ensureMessage: async ({ runId: externalRunId, messageId }) => {
    const cid = String(conversationId.value || '').trim()
    if (!cid) return null
    const existing = (messages.value as Array<Record<string, unknown>>).find(
      (item) => String(item.id || '') === messageId,
    )
    if (existing) {
      // 历史里已有这条消息（刷新/换入口/换端进入）：不能因为「找到了」就放弃接管，
      // 否则进行中的步骤永远看不到。清空已落库的进度列表，由 after=0 回放重建
      // （避免与历史 steps 重复）；answer 保留，终态 reload 会覆盖为完整答案。
      existing.agent_thoughts = []
      return existing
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
    const placeholder = {
      id: messageId,
      conversation_id: cid,
      query: queryText,
      image_urls: [],
      audio_urls: [],
      video_urls: [],
      answer: '',
      answer_parts: [] as unknown[],
      artifacts: [] as unknown[],
      agent_thoughts: [],
      latency: 0,
      total_token_count: 0,
      loading: true,
      render_id: createChatRenderId('external-run'),
    }
    externalRunConversationId = cid
    messages.value = [placeholder as never, ...(messages.value as never[])]
    await scrollToBottom()
    // **必须返回数组里的那个对象**：messages 是响应式数组，unshift 后元素被包成 Proxy；
    // 返回原始对象会让后续帧改到未托管对象上（帧收到但界面不更新）。
    return (messages.value[0] ?? placeholder) as unknown as Record<string, unknown>
  },
  onEvent: (event, message, state) => {
    const result = applyChatStreamEvent(message as never, event as never, state)
    if (
      String(event?.event || '') === QueueEvent.agentEnd &&
      (message as { loading?: boolean })
    ) {
      ;(message as { loading?: boolean }).loading = false
    }
    void scrollToBottom()
    return result.state
  },
  onFinished: async () => {
    if (
      !externalRunConversationId ||
      externalRunConversationId !== conversationId.value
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

const pickerVisible = ref(false)

/** 会话内「新建会话」：与列表页一致，先选执行环境再进入。 */
const onPickPlace = (payload: { type: 'cloud' | 'device'; deviceId: string }) => {
  void router.push({
    path: '/m/session/new',
    query: payload.type === 'cloud' ? {} : { device_id: payload.deviceId },
  })
}

/* ---------------- 附件 / 语音 / 产物预览 ---------------- */

/**
 * 统一附件入口（2026-12-04）：与桌面 HomeView 同一套分流规则。
 * 移动端此前只有一个 accept="image/*" 的 input，文档/音视频根本传不了。
 */
const onAttachmentChange = async (event: Event) => {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (files.length === 0) return
  const grouped = classifyFiles(files)
  for (const file of grouped.unsupported) {
    Message.warning(
      t('chat.composer.unsupportedType', {
        extension: attachmentExtension(file.name) || '未知',
      }),
    )
  }
  const run = async (
    kind: 'image' | 'audio' | 'video' | 'document',
    list: File[],
  ) => {
    for (const file of list) {
      const current =
        kind === 'image'
          ? imageUrls.value.length
          : kind === 'audio'
            ? audioUrls.value.length
            : kind === 'video'
              ? videoUrls.value.length
              : documentKeys.value.length
      if (checkAttachment(file, current)) {
        // 具体原因由 checkAttachment 给出，这里统一提示「超限/过大」
        Message.warning(
          t('chat.composer.fileTooLarge', {
            name: file.name,
            limit: Math.round(
              ATTACHMENT_MAX_BYTES[
                kind as Exclude<typeof kind, never>
              ] / (1024 * 1024),
            ),
          }),
        )
        continue
      }
      try {
        if (kind === 'image') {
          uploadFileLoading.value = true
          const resp = await uploadImage(file)
          const url = String(resp?.data?.image_url || '')
          if (url) imageUrls.value.push(url)
        } else if (kind === 'audio') {
          audioUploadFileLoading.value = true
          const resp = await uploadAudio(file)
          const url = String(resp?.data?.audio_url || '')
          if (url) audioUrls.value.push(url)
        } else if (kind === 'video') {
          videoUploadFileLoading.value = true
          const resp = await uploadVideo(file)
          const url = String(resp?.data?.video_url || '')
          if (url) videoUrls.value.push(url)
        } else {
          documentUploadLoading.value = true
          // 手机端优先分片：content:// 文件没有稳定路径（Android Scoped Storage），
          // 服务端无法按路径读；而手机视频/PPT 动辄几百 MB，单次 multipart 传不了。
          // 小文件仍走单次上传（少一次 init/complete 往返）。
          if (file.size > ATTACHMENT_CHUNKED_THRESHOLD) {
            const result = await uploadAttachmentChunked(file, file.name)
            documentKeys.value.push(result.key)
            documentNames.value.push(result.name || file.name)
          } else {
            const resp = await uploadDocument(file)
            const key = String(resp?.data?.key || '')
            if (key) {
              documentKeys.value.push(key)
              documentNames.value.push(String(resp?.data?.name || file.name))
            }
          }
        }
      } catch {
        Message.error(t('chat.composer.uploadFailedNamed', { name: file.name }))
      } finally {
        uploadFileLoading.value = false
        audioUploadFileLoading.value = false
        videoUploadFileLoading.value = false
        documentUploadLoading.value = false
      }
    }
  }
  await run('image', grouped.image)
  await run('audio', grouped.audio)
  await run('video', grouped.video)
  await run('document', grouped.document)
}

const removeImage = (index: number) => {
  imageUrls.value.splice(index, 1)
}

const removeDocument = (index: number) => {
  documentKeys.value.splice(index, 1)
  documentNames.value.splice(index, 1)
}

const startRecord = async () => {
  if (isRecording.value) return
  // 录音即打断当前回答：与桌面 HomeView 的 barge-in 语义一致
  if (busy.value) {
    await stop()
    await waitForRef(busy)
  }
  recorder = new AudioRecorder() as unknown as RecorderLike
  try {
    isRecording.value = true
    await recorder.start()
    Message.success(t('mobile.chat.recordingStarted'))
  } catch {
    isRecording.value = false
    recorder = null
    Message.error(t('mobile.chat.recordingFailed'))
  }
}

const stopRecord = async () => {
  if (!recorder) return
  try {
    await recorder.stop()
    const blob = recorder.getWAVBlob()
    await handleAudioToText(blob)
    query.value = audioText.value
  } catch {
    Message.error(t('mobile.chat.recordingFailed'))
  } finally {
    isRecording.value = false
    recorder = null
  }
}

const openArtifactPreview = (part: {
  name?: string
  url?: string
  extension?: string
}) => {
  const url = String(part.url || '').trim()
  // 与 AiMessage 同一安全边界：只接受 http(s) 或站内路径
  if (!/^https?:\/\//i.test(url) && !url.startsWith('/')) return
  artifactPreview.value = {
    name: String(part.name || ''),
    url,
    extension: String(part.extension || ''),
  }
  artifactPreviewVisible.value = true
}

const onSuggestedQuestion = (text: string) => {
  const next = String(text || '').trim()
  if (!next) return
  query.value = next
  void send()
}

/* ---------------- 执行位置与能力 ---------------- */

const loadDevice = async () => {
  if (!deviceId.value) {
    deviceName.value = ''
    deviceOnline.value = true
    return
  }
  // 在线态只读位置聚合（服务端按机器身份归并）：旧 device_id 被解绑、机器以
  // 新身份在线时仍应显示「在线」，不能拿设备列表按 device_id 自行比对。
  try {
    const resp = await getConversationPlacements()
    const placement = (resp.data || []).find(
      (item) => item.type === 'device' && item.device_id === deviceId.value,
    )
    deviceName.value = placement?.name || ''
    deviceOnline.value = placement ? Boolean(placement.online) : false
  } catch {
    deviceName.value = ''
    deviceOnline.value = true
  }
}

const loadCapabilities = async () => {
  try {
    await loadAssistantAgentCapabilities()
  } catch {
    // 能力读取失败时保守禁用图片上传，避免上传后才失败
  }
}

/**
 * 回到前台时补齐历史：iOS/Android 都可能挂起页面导致 SSE 断开，后端会把
 * 已生成内容落库；这里重拉一次，避免用户只看到半截气泡。
 */
const onVisibilityChange = () => {
  if (document.visibilityState !== 'visible') return
  if (runId.value) {
    // 任务可能在后台继续跑；回前台先补一次状态，再决定是否重拉历史
    startRunPolling()
    void pollRunOnce()
    return
  }
  if (!busy.value && conversationId.value) {
    void loadConversationMessagesWithPage(conversationId.value, true)
  }
}

onMounted(() => {
  void loadCapabilities()
  void loadDevice()
  void openSession().then(consumeDraft)
  chatQueue.startPolling()
  // 队列变化（入队/认领/跨端暂停）由服务端推送，唤醒本地队列刷新
  offRealtimeSignal = subscribeRealtimeSignal(({ signal }) => {
    if (signal === 'chat_queue' || signal === 'running_tasks') chatQueue.wakePolling()
  })
  document.addEventListener('visibilitychange', onVisibilityChange)
})
watch(() => route.params.id, () => {
  void openSession().then(consumeDraft)
})
watch(deviceId, loadDevice)
watch(conversationId, () => {
  void chatQueue.refresh()
})
onUnmounted(() => {
  document.removeEventListener('visibilitychange', onVisibilityChange)
  offRealtimeSignal?.()
  offRealtimeSignal = null
  stopRunPolling()
  chatQueue.stopPolling()
  if (recorder) {
    try {
      void recorder.stop()
    } catch {
      /* 卸载时停止录音失败不阻断页面销毁 */
    }
    recorder = null
  }
})
</script>

<style scoped>
.m-chat {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}
.m-chat__head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: calc(8px + env(safe-area-inset-top, 0px)) 12px 4px;
  flex: 0 0 auto;
}
.m-chat__title {
  flex: 1;
  min-width: 0;
  font-size: 15px;
  font-weight: 500;
  color: var(--aicss-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-align: center;
  padding: 4px;
}
.m-iconbtn {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  color: var(--aicss-text-2);
  width: 34px;
  height: 34px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex: 0 0 auto;
}
.m-iconbtn:hover { background: var(--aicss-surface-2); }

.m-chat__meta {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 14px 4px;
  flex: 0 0 auto;
  font-size: 11.5px;
  color: var(--aicss-muted);
}
.m-chat__place {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.m-chat__running {
  flex: 0 0 auto;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}
.m-chat__offline {
  flex: 0 0 auto;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--aicss-warning-soft);
  color: var(--aicss-warning);
}
.m-hidden { display: none; }

.m-chat__stream {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  padding: 6px 12px 4px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.m-chat__turn { display: flex; flex-direction: column; gap: 14px; }
.m-chat__state { color: var(--aicss-muted); text-align: center; padding: 12px 0; }

.m-chat__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 48px 20px;
  text-align: center;
  color: var(--aicss-muted);
}
.m-chat__empty-icon { font-size: 30px; color: var(--aicss-subtle); }
.m-chat__empty-hint { font-size: 12px; margin: 0; }

.m-chat__composer {
  flex: 0 0 auto;
  padding: 6px 12px calc(10px + env(safe-area-inset-bottom, 0));
}
/* 机密记忆确认 / 澄清卡：贴在输入区上方（2026-12-05 前端审计补） */
.m-chat__prompt {
  flex: 0 0 auto;
  padding: 8px 12px 0;
}
</style>
