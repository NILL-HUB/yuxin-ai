<template>
  <div class="wc">
    <div ref="streamEl" class="wc-stream">
      <p v-if="historyLoading" class="wc-state">{{ t('mobile.common.loading') }}</p>

      <div
        v-for="item in displayMessages"
        :key="item.render_id || item.id || item.created_at"
        class="wc-turn"
      >
        <human-message
          v-if="item.query || (item.image_urls && item.image_urls.length)"
          :query="item.query || ''"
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
          :credits="resolveCredits(item)"
          :artifacts="item.artifacts || []"
          :latency="item.latency || 0"
          :total_token_count="item.total_token_count || 0"
          :loading="Boolean(item.loading)"
          :show_feedback="false"
          agent_thought_variant="inline"
          :agent_thought_default_visible="false"
          message_class=""
          :artifact_preview="openArtifactPreview"
          :stopped="Boolean(item.stopped || item.status === 'stop')"
        />
      </div>

      <p v-if="routing" class="wc-routing">{{ t('mobile.home.routing') }}</p>

      <!-- 发送/加载失败提示（2026-12-05 审计补）：此前 composable 维护了
           `error`（historyFailed / failed），但本组件既不解构也不渲染 →
           组件模式下网络中断/接口 5xx 时占位卡停在 loading，用户看不到任何原因。 -->
      <p v-if="error" class="wc-error">{{ t(`widget.chat.${error}`) }}</p>

      <div v-if="candidates.length" class="wc-clarify">
        <p class="wc-clarify-title">{{ t('mobile.home.clarifyTitle') }}</p>
        <button
          v-for="item in candidates"
          :key="item.conversation_id"
          type="button"
          class="wc-cand"
          @click="pickCandidate(item)"
        >
          <span class="wc-cand-main">
            <span class="wc-cand-title">{{ item.title || t('widget.noSession') }}</span>
            <span class="wc-cand-sub">{{ item.summary }}</span>
          </span>
          <span class="wc-cand-chev">›</span>
        </button>
        <button type="button" class="wc-clarify-none" @click="startNewFromClarify">
          {{ t('mobile.home.noneOfThem') }}
        </button>
      </div>

      
      <div v-if="!displayMessages.length && !historyLoading" class="wc-empty">
        <p class="wc-empty-title">{{ t('widget.chat.emptyTitle') }}</p>
        <p class="wc-empty-hint">{{ t('widget.chat.emptyHint') }}</p>
      </div>
    </div>

    <div class="wc-composer">
      <!-- 与完整面板同款：会话累计消耗（组件里此前只有单条消息消耗，看不到总账） -->
      <div
        v-if="sessionCredits > 0"
        class="wc-credits"
        data-test="widget-session-credits"
      >
        <BillingUsageIndicator :events="[]" :session-total="sessionCredits" />
      </div>
      <TaskDock v-if="conversationId" :conversation-id="conversationId" />
      <ChatComposer
        v-model="query"
        draft-key="widget"
        :placeholder="t('widget.chat.placeholder')"
        :streaming="streaming || chatLoading || routing"
        :show-clear-button="false"
        :image-urls="imageUrls"
        :audio-urls="audioUrls"
        :video-urls="videoUrls"
        :document-names="documentNames"
        :show-image-previews="true"
        :upload-loading="uploadFileLoading"
        :audio-upload-loading="audioUploadLoading"
        :video-upload-loading="videoUploadLoading"
        :audio-to-text-loading="audioToTextLoading"
        :is-recording="isRecording"
        :voice-modes="['transcribe', 'interactive']"
        :allow-submit-while-streaming="false"
        size="default"
        @submit="submit"
        @stop="stop"
        @keydown="onComposerKeydown"
        @upload="triggerFileInput"
        @file-change="onFileChange"
        @remove-image="removeImage"
        @remove-audio="removeAudio"
        @remove-video="removeVideo"
        @remove-document="removeDocument"
        @start-record="startRecord"
        @stop-record="stopRecord"
        @voice-interactive="emit('liveVoice')"
      />
      <!-- 唯一附件入口：不设 accept（支持任意文件）；类型分流在上传 composable 内做 -->
      <input ref="fileInput" type="file" multiple class="wc-file" @change="onFileChange" />
      <div class="wc-meta">
        <ExecutionLocationChip
          variant="chip"
          :scope="executionScope"
          :device-id="executionDeviceId"
          :local-device-id="localDeviceId"
          :local-label="t('widget.sessions.device')"
          :disabled="streaming || chatLoading || routing"
          @select="handleExecutionSelect"
        />
        <span class="wc-chip">小钰</span>
        <span class="wc-meta-hint">{{ chatHint }}</span>
      </div>
    </div>

    <!-- 产物预览：组件窗口没有右侧工作台，点「预览」会空转（AiMessage 默认走
         openWorkbench）。这里复用移动端同一套 FilePreviewPanel 弹窗。 -->
    <MobileArtifactPreview
      v-model:visible="artifactPreviewVisible"
      :artifact="artifactPreview"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 组件 · 对话视图：完整对话（流式/工具卡/停止）+ 语音输入。
 * 消息渲染复用 AiMessage / HumanMessage / ChatComposer（与移动端/桌面同源）。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import AiMessage from '@/shared/components/AiMessage.vue'
import TaskDock from '@/user/components/TaskDock.vue'
import BillingUsageIndicator from '@/user/components/BillingUsageIndicator.vue'
import HumanMessage from '@/shared/components/HumanMessage.vue'
import ChatComposer from '@/shared/components/ChatComposer.vue'
import ExecutionLocationChip from '@/shared/components/ExecutionLocationChip.vue'
import { ASSISTANT_APP } from '@/shared/config/brand'
import { getDesktopDeviceId } from '@/shared/config'
import { useAccountStore } from '@/shared/stores/account'
import { useAudioToText } from '@/shared/hooks/use-audio'
import { useChatAttachments } from '@/shared/hooks/use-chat-attachments'
import { createAudioRecorder } from '@/shared/utils/audio-recorder'
import type { AudioRecorderLike } from '@/shared/utils/audio-recorder'
import { useWidgetChat } from '../use-widget-chat'
import { homeRoute } from '@/shared/services/assistant-agent'
import {
  getConversationExecutionTarget,
  updateConversationExecutionTarget,
} from '@/shared/services/conversation'
import type { HomeRouteCandidate } from '@/shared/services/assistant-agent'
import MobileArtifactPreview, { type MobileArtifact } from '@/mobile/MobileArtifactPreview.vue'
import { Message } from '@arco-design/web-vue'

const props = withDefaults(defineProps<{ initialConversationId?: string }>(), {
  initialConversationId: '',
})
const emit = defineEmits<{
  (event: 'sent', conversationId: string): void
  (event: 'conversation', conversationId: string): void
  /** 展开态语音菜单选「互动式对话」：交给容器启动实时语音面板 */
  (event: 'liveVoice'): void
}>()

const { t } = useI18n()
const accountStore = useAccountStore()
const { loading: audioToTextLoading, text: audioText, handleAudioToText } = useAudioToText()

// 桌面客户端默认在本机执行（与完整面板同一权威来源）；Web 构建为空 → 云端。
const localDeviceId = getDesktopDeviceId() || undefined

// 产物预览：组件窗口没有右侧工作台（AiMessage 默认调 openWorkbench，状态变了
// 但无组件渲染 → 点「预览」空转）。改为复用移动端弹窗预览（同一 FilePreviewPanel）。
const artifactPreview = ref<MobileArtifact | null>(null)
const artifactPreviewVisible = ref(false)
const openArtifactPreview = (part: { name?: string; url?: string; extension?: string }) => {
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

// 执行位置可切换（本机 / 其他设备 / 云端）：默认当前这台机器；已有会话以服务端
// 绑定为准（续聊云端会话不会被静默改绑）。写入仍由后端 ExecutionTarget 校验，
// 本组件只做选择与展示（与完整面板共用 ExecutionLocationChip）。
type ExecutionScope = 'cloud' | 'device'
const executionScope = ref<ExecutionScope>(localDeviceId ? 'device' : 'cloud')
const executionDeviceId = ref<string>(localDeviceId || '')
const deviceForSend = computed(() =>
  executionScope.value === 'device' ? executionDeviceId.value : '',
)

const applyExecutionTarget = (target?: {
  scope?: string
  device_id?: string
} | null) => {
  const scope: ExecutionScope = target?.scope === 'device' ? 'device' : 'cloud'
  executionScope.value = scope
  executionDeviceId.value = scope === 'device' ? String(target?.device_id || '') : ''
}

const resetExecutionLocation = () => {
  executionScope.value = localDeviceId ? 'device' : 'cloud'
  executionDeviceId.value = localDeviceId || ''
}

const loadExecutionLocation = async (conversationIdValue: string) => {
  if (!conversationIdValue) {
    resetExecutionLocation()
    return
  }
  try {
    const resp = await getConversationExecutionTarget(conversationIdValue)
    applyExecutionTarget(resp.data)
  } catch {
    // 读取失败保留当前展示；下一次进入会话会重试
  }
}

const handleExecutionSelect = async (payload: {
  scope: ExecutionScope
  deviceId: string
}) => {
  if (streaming.value || chatLoading.value || routing.value) {
    Message.warning(t('home.execution.streamingDisabled'))
    return
  }
  const nextScope: ExecutionScope = payload.scope === 'device' ? 'device' : 'cloud'
  const nextDeviceId = nextScope === 'device' ? String(payload.deviceId || '') : ''
  if (nextScope === 'device' && !nextDeviceId) return
  const previous = { scope: executionScope.value, deviceId: executionDeviceId.value }
  executionScope.value = nextScope
  executionDeviceId.value = nextDeviceId
  // 新会话尚未落库：选择先留在本地，第一条消息携带 device_id 完成绑定。
  if (!conversationId.value) return
  try {
    const resp = await updateConversationExecutionTarget(conversationId.value, {
      scope: nextScope,
      device_id: nextDeviceId,
    })
    applyExecutionTarget(resp.data)
    Message.success(t('home.execution.updateSuccess'))
  } catch {
    executionScope.value = previous.scope
    executionDeviceId.value = previous.deviceId
    Message.error(t('home.execution.updateFailed'))
  }
}

/** 单条消息消耗：服务端回填优先；实时 item.credits 兜底；未知为 -1（不显示）。 */
const resolveCredits = (item: { id?: string; credits?: number }) => {
  const persisted = messageCreditsById.value[String(item.id || '')]
  if (typeof persisted === 'number') return persisted
  if (typeof item.credits === 'number') return item.credits
  return -1
}

// 附件：`+` 一个入口收全部类型（与完整面板同一实现）
const imageUrls = ref<string[]>([])
const audioUrls = ref<string[]>([])
const videoUrls = ref<string[]>([])
const documentKeys = ref<string[]>([])
const documentNames = ref<string[]>([])
const fileInput = ref<HTMLInputElement | null>(null)
const {
  imageUploadLoading: uploadFileLoading,
  audioUploadLoading: audioUploadLoading,
  videoUploadLoading: videoUploadLoading,
  handleFiles: uploadAttachmentFiles,
} = useChatAttachments({
  imageUrls,
  audioUrls,
  videoUrls,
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

const onFileChange = async (event: Event) => {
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

const removeImage = (index: number) => {
  imageUrls.value.splice(index, 1)
}
const removeAudio = (index: number) => {
  audioUrls.value.splice(index, 1)
}
const removeVideo = (index: number) => {
  videoUrls.value.splice(index, 1)
}
const removeDocument = (index: number) => {
  documentKeys.value.splice(index, 1)
  documentNames.value.splice(index, 1)
}

const {
  conversationId,
  chatLoading,
  historyLoading,
  displayMessages,
  streaming,
  // 失败提示（2026-12-05 审计补）：composable 一直维护它，此前这里没解构 →
  // 组件模式网络中断/5xx 时占位卡停在 loading，零失败反馈。
  error,
  loadHistory,
  messageCreditsById,
  sessionCredits,
  reset,
  send,
  stop,
} = useWidgetChat()

// 首轮会话 id 由服务端建会话后立即下发：收起态状态栏要靠它开始轮询任务进度，
// 不能等整轮流式结束（`sent` 事件在回答完成后才发）。
watch(conversationId, (id) => {
  if (id) emit('conversation', id)
})

const query = ref('')
const isRecording = ref(false)
const routing = ref(false)

// 会话切换后以服务端绑定为准（放在 conversationId/routing 初始化之后，避免 setup TDZ）
watch(conversationId, (id) => void loadExecutionLocation(String(id || '')), {
  immediate: true,
})
const candidates = ref<HomeRouteCandidate[]>([])
const pendingText = ref('')
const streamEl = ref<HTMLElement | null>(null)
let recorder: AudioRecorderLike | null = null

const chatHint = computed(() =>
  streaming.value ? t('widget.chat.thinking') : t('widget.hint'),
)

const scrollToBottom = async () => {
  await nextTick()
  if (streamEl.value) streamEl.value.scrollTop = streamEl.value.scrollHeight
}

const submit = async () => {
  const text = query.value.trim()
  const images = [...imageUrls.value]
  const attachments = {
    audio_urls: [...audioUrls.value],
    video_urls: [...videoUrls.value],
    file_urls: [...documentKeys.value],
  }
  const hasAttachments =
    images.length > 0 ||
    attachments.audio_urls.length > 0 ||
    attachments.video_urls.length > 0 ||
    attachments.file_urls.length > 0
  if ((!text && !hasAttachments) || streaming.value || routing.value) return
  query.value = ''
  imageUrls.value = []
  audioUrls.value = []
  videoUrls.value = []
  documentKeys.value = []
  documentNames.value = []
  await scrollToBottom()

  // 指代路由只对「纯文本」生效（带图是新内容，直接按新会话发送）：
  // 新会话说「上次那个…」自动续接旧会话。
  if (!conversationId.value && text && !images.length) {
    routing.value = true
    try {
      const resp = await homeRoute(text)
      const data = resp.data
      if (data.decision === 'resume' && data.conversation_id) {
        await loadHistory(data.conversation_id)
        await send(text, deviceForSend.value, images, attachments)
        emit('sent', conversationId.value)
        return
      }
      if (data.decision === 'clarify' && data.candidates?.length) {
        pendingText.value = text
        candidates.value = data.candidates
        return
      }
    } catch {
      /* 路由失败按新会话继续 */
    } finally {
      routing.value = false
    }
  }

  try {
    await send(text, deviceForSend.value, images, attachments)
    emit('sent', conversationId.value)
  } catch {
    /* 错误已在 hook 内标记 */
  } finally {
    await scrollToBottom()
  }
}

const pickCandidate = async (item: HomeRouteCandidate) => {
  const text = pendingText.value
  candidates.value = []
  pendingText.value = ''
  await loadHistory(item.conversation_id)
  if (!text) return
  await send(text, deviceForSend.value)
  emit('sent', conversationId.value)
}

const startNewFromClarify = async () => {
  const text = pendingText.value
  candidates.value = []
  pendingText.value = ''
  if (!text) return
  await send(text, deviceForSend.value)
  emit('sent', conversationId.value)
}

const startRecord = async () => {
  if (isRecording.value) return
  recorder = createAudioRecorder()
  try {
    isRecording.value = true
    await recorder.start()
  } catch {
    isRecording.value = false
    recorder = null
  }
}

const stopRecord = async () => {
  if (!recorder) return
  try {
    await recorder.stop()
    await handleAudioToText(recorder.getWAVBlob())
    if (audioText.value) query.value = audioText.value
  } catch {
    /* 转写失败保留手输 */
  } finally {
    isRecording.value = false
    recorder = null
  }
}

const openConversation = async (id: string) => {
  candidates.value = []
  pendingText.value = ''
  imageUrls.value = []
  audioUrls.value = []
  videoUrls.value = []
  documentKeys.value = []
  documentNames.value = []
  await loadHistory(id)
  await scrollToBottom()
}

const startNew = () => {
  reset()
  query.value = ''
  imageUrls.value = []
  audioUrls.value = []
  videoUrls.value = []
  documentKeys.value = []
  documentNames.value = []
  candidates.value = []
  pendingText.value = ''
}

/** 收起态胶囊把文字交给对话：走同一套指代路由与发送流程（面板随后展开）。 */
const onComposerKeydown = (event: KeyboardEvent) => {
  // 与完整面板同语义：Enter 发送，Shift+Enter 换行，输入法合成中不拦截。
  if (
    event.key !== 'Enter' ||
    event.shiftKey ||
    event.ctrlKey ||
    event.metaKey ||
    event.altKey ||
    event.isComposing
  ) {
    return
  }
  event.preventDefault()
  void submit()
}

const sendText = async (text: string) => {
  const value = text.trim()
  if (!value || streaming.value) return
  query.value = value
  await submit()
}

defineExpose({ openConversation, startNew, sendText, conversationId })

onMounted(async () => {
  if (props.initialConversationId) {
    await openConversation(props.initialConversationId)
  }
})

onUnmounted(() => {
  if (recorder) {
    try {
      void recorder.stop()
    } catch {
      /* 忽略 */
    }
    recorder = null
  }
})
</script>

<style scoped>
.wc {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
/* 系统文件选择框由 ChatComposer 上传按钮触发，input 只做载体 */
.wc-file {
  display: none;
}
.wc-stream {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 14px 8px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.wc-turn {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.wc-state {
  margin: 8px 0;
  text-align: center;
  font-size: 11.5px;
  color: var(--aicss-muted);
}
.wc-routing {
  margin: 8px 0;
  text-align: center;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--aicss-accent-text);
}
/* 失败提示（2026-12-05 审计补）：用 danger 语义 token，与 routing 同尺寸 */
.wc-error {
  margin: 8px 0;
  text-align: center;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--aicss-danger);
}
.wc-clarify {
  margin-top: 4px;
  padding: 12px;
  border-radius: 14px;
  border: 1px solid var(--aicss-border);
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.wc-clarify-title {
  margin: 0;
  font-size: 11.5px;
  font-weight: 700;
  color: var(--aicss-text-2);
}
.wc-cand {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 10px;
  border-radius: 10px;
  border: 1px solid var(--aicss-border);
  background: color-mix(in srgb, var(--aicss-surface-2) calc(100% * var(--wv-bg-fill, 1)), transparent);
  text-align: left;
  cursor: pointer;
  font: inherit;
}
.wc-cand:hover {
  border-color: var(--aicss-accent);
}
.wc-cand-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.wc-cand-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wc-cand-sub {
  font-size: 10.5px;
  color: var(--aicss-subtle);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.wc-cand-chev {
  color: var(--aicss-subtle);
}
.wc-clarify-none {
  align-self: center;
  border: 0;
  background: transparent;
  color: var(--aicss-accent-text);
  font: inherit;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  padding: 2px 6px;
}
.wc-empty {
  margin: auto;
  text-align: center;
  padding: 24px 12px;
}
.wc-empty-title {
  margin: 0;
  font-size: 16px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wc-empty-hint {
  margin: 8px 0 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
.wc-composer {
  flex: 0 0 auto;
  padding: 6px 12px 12px;
  border-top: 1px solid var(--aicss-border);
}

.wc-credits {
  display: flex;
  /* 与完整面板一致：小胶囊居中，静态展示（不加动效） */
  justify-content: center;
  padding: 0 2px 6px;
}
.wc-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
  /* 窗口右下角是置顶铆钉（WidgetShell .wv-pin），右侧留出点击区不挡提示文案 */
  padding-right: 32px;
}
.wc-chip {
  font-size: 10px;
  padding: 3px 9px;
  border-radius: 999px;
  color: var(--aicss-text-2);
  background: color-mix(in srgb, var(--aicss-surface-2) calc(100% * var(--wv-bg-fill, 1)), transparent);
  border: 1px solid var(--aicss-border);
}
.wc-chip.brand {
  color: var(--aicss-accent-text);
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
  border-color: transparent;
}
.wc-meta-hint {
  margin-left: auto;
  font-size: 10px;
  color: var(--aicss-subtle);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
