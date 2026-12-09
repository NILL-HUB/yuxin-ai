<script setup lang="ts">
/**
 * 我的应用 · 对话面板
 *
 * 直接复用现成的 agent 聊天框（ChatMessageTimeline + ChatComposer + AiMessage），
 * 与应用调试/商店预览保持一致的渲染能力（思考过程、任务进度卡、产物、建议追问、
 * 工具确认、停止生成、图片输入、语音输入）。
 *
 * 后端 agent = 用户长期记忆 + 该应用的工具插件/知识库/上下文
 * （由 `POST /my/apps/<app_id>/chat` → `AppDebugService.debug_chat` 提供；
 *  停止为 `POST /my/apps/<app_id>/chat/<task_id>/stop`，与 chat 同一道使用权校验）。
 */
import ChatComposer from '@/shared/components/ChatComposer.vue'
import ChatSubmitChoiceModal from '@/shared/components/ChatSubmitChoiceModal.vue'
import ChatMessageTimeline from '@/shared/components/chat/ChatMessageTimeline.vue'
import ToolConfirmationCard from '@/shared/components/ToolConfirmationCard.vue'
import { useGenerateSuggestedQuestions } from '@/shared/hooks/use-ai'
import { useAudioToText, waitForRef } from '@/shared/hooks/use-audio'
import { useChatAttachments } from '@/shared/hooks/use-chat-attachments'
import { useChatQueryInput } from '@/shared/hooks/use-chat-query-input'
import { useChatQueue } from '@/shared/hooks/use-chat-queue'
import { subscribeRealtimeSignal } from '@/shared/services/realtime-signal'
import { useExternalRunStream } from '@/shared/hooks/use-external-run-stream'
import { waitForIdleOrTimeout } from '@/shared/utils/wait-for-idle'
import { connectRunStream, isSyntheticFrame } from '@/shared/utils/run-stream'
import type { ChatQueueItem } from '@/shared/services/chat-queue'
import { getChatRunStatus, stopChatRun } from '@/shared/services/assistant-agent'
import { chatWithMyApp, stopMyAppChat } from '@/user/services/my-apps'
import {
  confirmToolConfirmation,
  postToolConfirmationCancel,
} from '@/shared/services/tool-confirmation'
import { useAccountStore } from '@/shared/stores/account'
import { Message } from '@arco-design/web-vue'
import AudioRecorder from 'js-audio-recorder'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  applyChatStreamEvent,
  withChatRenderId,
  type RenderableStreamMessage,
  type StreamEventResponse,
  type StreamState,
  type ToolConfirmationPrompt,
} from '@/shared/views/chat-stream'

type MyAppChatMessage = RenderableStreamMessage & {
  query: string
  image_urls: string[]
  suggested_questions: string[]
}

type RecorderLike = {
  start: () => Promise<unknown>
  stop: () => void | Promise<unknown>
  getWAVBlob: () => Blob
}

const props = defineProps({
  app: { type: Object, default: () => ({}), required: true },
  sourceLabel: { type: String, default: '' },
})

const { t } = useI18n()
const accountStore = useAccountStore()
const activeAccount = computed(() => ({
  name:
    String(accountStore.account?.name || '').trim() ||
    String(accountStore.account?.email || '').split('@')[0] ||
    '',
  avatar: String(accountStore.account?.avatar || '').trim(),
}))

const { query, queryTextareaRef, adjustQueryTextareaHeight } = useChatQueryInput({
  getDraftKey: () => `my-apps:chat-query:${String(props.app?.id ?? '')}`,
  minHeight: 32,
  maxHeight: 96,
})

const messages = ref<MyAppChatMessage[]>([])
const loading = ref(false)
const taskId = ref('')
const conversationId = ref('')
const toolConfirmationPrompt = ref<ToolConfirmationPrompt | null>(null)
const timelineRef = ref<{ scrollToBottom?: () => void } | null>(null)

// 对话排队：应用对话（debugger 会话）与助手共用同一套服务端队列。
const chatQueue = useChatQueue({
  scope: 'my-app',
  // 服务端派发：下一条由 worker 自动发起，本端只展示/接管
  enableClientDispatch: false,
  pollIntervalMs: 2000,
  getConversationId: () => conversationId.value,
  isRunning: () => loading.value,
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
// 本轮 run_id（由流帧回写；停止优先走 run stop）
const activeRunId = ref('')
const image_urls = ref<string[]>([])
const audio_urls = ref<string[]>([])
const video_urls = ref<string[]>([])
const documentKeys = ref<string[]>([])
const documentNames = ref<string[]>([])
const fileInput = ref<HTMLInputElement | null>(null)
const isRecording = ref(false)
const audioBlob = ref<Blob | null>(null)
let recorder: RecorderLike | null = null

const { suggested_questions, handleGenerateSuggestedQuestions } = useGenerateSuggestedQuestions()
const { loading: audioToTextLoading, text, handleAudioToText } = useAudioToText()
// 附件：`+` 一个入口收全部类型（图片/语音/视频/文档），与主对话同一实现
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

const setQueryTextareaRef = (element: HTMLTextAreaElement | null) => {
  queryTextareaRef.value = element
}

const setFileInputRef = (element: HTMLInputElement | null) => {
  fileInput.value = element
}

const createStreamMessage = (queryText: string): MyAppChatMessage =>
  withChatRenderId(
    {
      id: '',
      conversation_id: conversationId.value,
      answer: '',
      answer_parts: [],
      artifacts: [],
      latency: 0,
      total_token_count: 0,
      agent_thoughts: [],
      query: queryText,
      image_urls: [...image_urls.value],
      audio_urls: [...audio_urls.value],
      video_urls: [...video_urls.value],
      suggested_questions: [],
    },
    'my-app',
  )

const resetConversation = () => {
  messages.value = []
  conversationId.value = ''
  toolConfirmationPrompt.value = null
  suggested_questions.value = []
  query.value = ''
  image_urls.value = []
  audio_urls.value = []
  video_urls.value = []
  documentKeys.value = []
  documentNames.value = []
}

let userStopped = false

const handleSubmit = async () => {
  const currentQuery = query.value.trim()
  // 后端 /my/apps/<id>/chat 要求 query 非空（附件只能随提问一起带），
  // 这里保持同一口径，避免「只发附件」在服务端 400 后界面无提示。
  if (!currentQuery) return
  activeRunId.value = ''
  if (loading.value) {
    // 运行中提交：弹「立即发送（打断）/ 排队等待」，不直接丢弃。
    chatQueue.openChoice({ query: currentQuery, imageUrls: [...image_urls.value] })
    return
  }
  userStopped = false

  const currentMessage = createStreamMessage(currentQuery)
  messages.value.unshift(currentMessage)
  await nextTick()
  void timelineRef.value?.scrollToBottom?.()

  const streamState: StreamState = {
    position: 0,
    message_id: '',
    task_id: '',
    conversation_id: conversationId.value,
    billingEvents: [],
  }
  const submitImageUrls = [...image_urls.value]
  const submitAttachments = {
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
  suggested_questions.value = []
  loading.value = true
  let consumedFrames = 0
  const handleStreamEvent = (eventResponse: Record<string, unknown>) => {
        if (!isSyntheticFrame(eventResponse)) consumedFrames += 1
        const eventData = eventResponse as { data?: { run_id?: string } }
        if (eventData?.data?.run_id) {
          activeRunId.value = String(eventData.data.run_id)
        }
        const streamResult = applyChatStreamEvent(
          currentMessage,
          eventResponse as StreamEventResponse,
          streamState,
        )
        streamState.position = streamResult.state.position
        streamState.message_id = streamResult.state.message_id
        streamState.task_id = streamResult.state.task_id
        taskId.value = streamResult.state.task_id
        streamState.conversation_id = streamResult.state.conversation_id
        if (streamResult.state.conversation_id) {
          conversationId.value = streamResult.state.conversation_id
        }
        if (streamResult.state.toolConfirmationPrompt) {
          toolConfirmationPrompt.value = streamResult.state.toolConfirmationPrompt
        }
        void timelineRef.value?.scrollToBottom?.()
  }

  try {
    await chatWithMyApp(
      String(props.app?.id),
      {
        query: currentQuery,
        image_urls: submitImageUrls,
        audio_urls: submitAttachments.audio_urls,
        video_urls: submitAttachments.video_urls,
        file_urls: submitAttachments.file_urls,
        conversation_id: conversationId.value,
      },
      handleStreamEvent,
    )
  } catch (error: unknown) {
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
      if (resumed.reason === 'exhausted' || resumed.reason === 'gone') {
        Message.warning(t('chat.streamInterrupted'))
      }
    } else {
      Message.error(error instanceof Error ? error.message : t('myApps.sendFailed'))
    }
  } finally {
    loading.value = false
    taskId.value = ''
    activeRunId.value = ''
  }

  // 流结束后生成建议追问（与其他对话入口一致），挂到本轮消息上渲染
  const completedMessageId = String(currentMessage.id || '')
  if (completedMessageId) {
    await handleGenerateSuggestedQuestions(completedMessageId)
    if (suggested_questions.value.length > 0) {
      currentMessage.suggested_questions = [...suggested_questions.value]
    }
  }
  // 队列驱动：本轮结束自动发送下一条；用户停止不自动续跑。
  chatQueue.notifyRoundFinished({ stoppedByUser: userStopped })
}

/* ---------------- 对话排队（与助手同源） ---------------- */

const sendQueuedMessage = (item: ChatQueueItem): boolean => {
  if (loading.value) return false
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
  const idle = await waitForIdleOrTimeout(() => loading.value, 8000)
  if (!idle) loading.value = false
  await chatQueue.resume()
  await handleSubmit()
}

// 服务端派发的排队任务：逐字接管（应用对话面板无历史分页，保留占位作为最终内容）。
let externalRunConversationId = ''

const externalRunStream = useExternalRunStream({
  getConversationId: () => conversationId.value,
  isOwnStreaming: () => loading.value,
  activeRunId: chatQueueActiveRunId,
  activeMessageId: chatQueueActiveMessageId,
  ensureMessage: async ({ runId: externalRunId, messageId }) => {
    const cid = String(conversationId.value || '').trim()
    if (!cid) return null
    const existing = messages.value.find(
      (item) => String(item.id || '') === messageId,
    )
    if (existing) {
      // 与其它对话入口同一口径：已有消息不清空也不放弃接管，交给 after=0 回放重建
      ;(existing as { agent_thoughts?: unknown[] }).agent_thoughts = []
      return existing as unknown as Record<string, unknown>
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
    const placeholder: MyAppChatMessage = withChatRenderId(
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
    ) as never
    externalRunConversationId = cid
    messages.value.unshift(placeholder)
    await nextTick()
    await nextTick()
    void timelineRef.value?.scrollToBottom?.()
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
    if (streamResult.state.toolConfirmationPrompt) {
      toolConfirmationPrompt.value = streamResult.state.toolConfirmationPrompt
    }
    void timelineRef.value?.scrollToBottom?.()
    return streamResult.state
  },
  onFinished: () => {
    externalRunConversationId = ''
  },
})

/** 停止生成：与 chat 同一道使用权校验（fork 应用的使用者也能停） */
const handleStop = async (options: { pauseQueue?: boolean } = {}) => {
  const targetRunId = activeRunId.value || String(chatQueueActiveRunId.value || '')
  if (!targetRunId && (!taskId.value || !loading.value)) return
  const pauseQueue = options.pauseQueue !== false
  userStopped = true
  if (pauseQueue) void chatQueue.pause()
  if (targetRunId) {
    try {
      await stopChatRun(targetRunId, { pauseQueue })
    } catch {
      // 任务可能刚好自然结束
    }
    return
  }
  try {
    await stopMyAppChat(String(props.app?.id), taskId.value)
  } catch {
    // 停止失败不阻塞用户：流会自行结束或超时
  }
}

const handleSubmitQuestion = async (question: string) => {
  query.value = question
  await handleSubmit()
}

// 开始录音：先停止正在运行的响应（barge-in），再进入录音
const handleStartRecord = async () => {
  await handleStop()
  await waitForRef(loading)

  recorder = new AudioRecorder()
  const currentRecorder = recorder
  try {
    isRecording.value = true
    await currentRecorder.start()
    Message.success(t('chat.composer.recordingStarted'))
  } catch {
    Message.error(t('chat.composer.recordingFailed'))
    isRecording.value = false
  }
}

// 停止录音：转写为文本填入输入框
const handleStopRecord = async () => {
  const currentRecorder = recorder
  if (!currentRecorder) return
  try {
    await currentRecorder.stop()
    audioBlob.value = currentRecorder.getWAVBlob()
    await handleAudioToText(audioBlob.value)
    query.value = text.value
    await nextTick(() => adjustQueryTextareaHeight())
  } catch {
    Message.error(t('chat.composer.recordingFailed'))
  } finally {
    isRecording.value = false
  }
}

const handleConfirmTool = async (id: string, remember = false) => {
  try {
    await confirmToolConfirmation(id, remember)
    // 确认即收起卡片；执行进度由对话内工具卡承载，不再要求用户点「知道了」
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
    // 取消失败不阻塞用户体验
  }
}

const handleDismissToolConfirmation = () => {
  toolConfirmationPrompt.value = null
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
  void handleSubmit()
}

watch(query, () => adjustQueryTextareaHeight())

// 切换应用时重置会话，避免把上一个应用的上下文带过来
watch(
  () => String(props.app?.id ?? ''),
  () => {
    resetConversation()
    void chatQueue.refresh()
  },
)

onMounted(() => {
  void nextTick(() => adjustQueryTextareaHeight())
  chatQueue.startPolling()
  offRealtimeSignal = subscribeRealtimeSignal(({ signal }) => {
    if (signal === 'chat_queue' || signal === 'running_tasks') chatQueue.wakePolling()
  })
})

onUnmounted(() => {
  offRealtimeSignal?.()
  offRealtimeSignal = null
  chatQueue.stopPolling()
})
</script>

<template>
  <div class="flex h-full min-h-0 flex-col overflow-hidden">
    <div class="flex-1 min-h-0 flex flex-col overflow-hidden">
      <div v-if="messages.length > 0" class="flex-1 min-h-0 overflow-hidden flex flex-col px-4 sm:px-6">
        <chat-message-timeline
          ref="timelineRef"
          class="flex-1 min-h-0"
          :messages="messages"
          :account="activeAccount"
          :app="props.app"
          :loading="loading || Boolean(externalRunStream.attachedRunId)"
          :text-to-speech-enable="false"
          :conversation_id="conversationId"
          @select-suggested-question="handleSubmitQuestion"
        />
      </div>
      <div
        v-else
        class="flex-1 min-h-0 flex flex-col gap-3 items-center justify-center overflow-hidden px-6"
      >
        <a-avatar :size="48" shape="square" class="rounded-lg" :image-url="props.app?.icon" />
        <div class="text-lg text-text-2">{{ props.app?.name }}</div>
        <p class="text-sm text-muted">{{ t('myApps.chatEmpty') }}</p>
        <span v-if="props.sourceLabel" class="my-chat-source-chip">{{ props.sourceLabel }}</span>
      </div>
    </div>

    <div class="w-full flex flex-col shrink-0 border-t border-border-c bg-surface">
      <div
        v-if="toolConfirmationPrompt"
        class="w-full max-w-[600px] mx-auto px-4 sm:px-6 pb-2 flex justify-center"
      >
        <ToolConfirmationCard
          :prompt="toolConfirmationPrompt"
          @confirm="handleConfirmTool"
          @cancel="handleCancelTool"
          @dismiss="handleDismissToolConfirmation"
        />
      </div>
      <div class="px-4 sm:px-6 pt-4">
        <chat-composer
          v-model="query"
          :draft-key="`my-app:${props.app?.id || 'unknown'}`"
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
          :show-voice-button="true"
          :show-clear-button="true"
          :clear-disabled="messages.length === 0"
          :upload-loading="uploadFileLoading"
          :submit-loading="loading"
          :streaming="loading"
          :audio-to-text-loading="audioToTextLoading"
          :is-recording="isRecording"
          :allow-submit-while-streaming="true"
          :queued-messages="chatQueueItems"
          :queue-paused="chatQueuePaused"
          :queue-claiming="chatQueueClaiming"
          :queue-active="Boolean(chatQueueActiveRunId)"
          :queued-active-query="chatQueueActiveQuery"
          :clear-title="t('myApps.clearSession')"
          :placeholder="t('myApps.inputPlaceholder')"
          @clear="resetConversation"
          @stop="() => handleStop()"
          @remove-queued="chatQueue.remove"
          @resume-queue="chatQueue.resume"
          @upload="triggerFileInput"
          @file-change="handleAttachmentChange"
          @remove-image="(index) => { image_urls.splice(index, 1) }"
          @remove-audio="(index) => { audio_urls.splice(index, 1) }"
          @remove-video="(index) => { video_urls.splice(index, 1) }"
          @remove-document="
            (index) => {
              documentKeys.splice(index, 1)
              documentNames.splice(index, 1)
            }
          "
          @start-record="handleStartRecord"
          @stop-record="handleStopRecord"
          @input="() => adjustQueryTextareaHeight()"
          @keydown="(event) => handleQueryKeydown(event)"
          @submit="handleSubmit"
        />
        <ChatSubmitChoiceModal
          :visible="chatQueueChoiceVisible"
          @queue="handleQueueChoice"
          @interrupt="handleQueueInterrupt"
        />
      </div>
      <div class="text-center text-muted text-xs py-4">
        {{ t('chat.messages.aiGeneratedDisclaimer') }}
      </div>
    </div>
  </div>
</template>

<style scoped>
.my-chat-source-chip {
  display: inline-flex;
  align-items: center;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  color: var(--aicss-text-2);
  padding: 2px 10px;
  font-size: 12px;
}
</style>
