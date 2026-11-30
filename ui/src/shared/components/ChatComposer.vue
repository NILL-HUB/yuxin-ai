<script setup lang="ts">
/**
 * 对话输入区（所有对话入口共用）。
 *
 * 布局对齐 ZCode：容器内自上而下 = 附件预览 → 文本域 → 工具行
 * （左：上传 / 语音 / 清空；右：发送，流式中变停止）。
 * 视觉一律走主题 token（--aicss-*），无玻璃/渐变/硬编码色值。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch, type PropType } from 'vue'
import { useI18n } from 'vue-i18n'
import {
  clearDraft,
  createDraftWriter,
  readDraft,
} from '@/shared/hooks/use-chat-draft'
import ChatQueueBar from '@/shared/components/ChatQueueBar.vue'
import type { ChatQueueItem } from '@/shared/services/chat-queue'

type ComposerSize = 'default' | 'compact'

const props = defineProps({
  modelValue: { type: String, default: '' },
  placeholder: { type: String, default: '' },
  size: { type: String as PropType<ComposerSize>, default: 'default' },
  textareaRefSetter: {
    type: Function as PropType<(element: HTMLTextAreaElement | null) => void>,
    default: undefined,
  },
  fileInputRefSetter: {
    type: Function as PropType<(element: HTMLInputElement | null) => void>,
    default: undefined,
  },
  imageUrls: { type: Array as PropType<string[]>, default: () => [] },
  /** 音频附件 URL（最多 3 段，仅展示文件名；转写在记忆写入时做） */
  audioUrls: { type: Array as PropType<string[]>, default: () => [] },
  audioUploadLoading: { type: Boolean, default: false },
  audioInputRefSetter: {
    type: Function as PropType<(element: HTMLInputElement | null) => void>,
    default: undefined,
  },
  /** 视频附件 URL（最多 2 段，转写/抽帧在记忆写入时做） */
  videoUrls: { type: Array as PropType<string[]>, default: () => [] },
  videoUploadLoading: { type: Boolean, default: false },
  videoInputRefSetter: {
    type: Function as PropType<(element: HTMLInputElement | null) => void>,
    default: undefined,
  },
  showImagePreviews: { type: Boolean, default: false },
  showClearButton: { type: Boolean, default: true },
  showUploadButton: { type: Boolean, default: true },
  uploadDisabled: { type: Boolean, default: false },
  uploadDisabledTitle: { type: String, default: '' },
  showVoiceButton: { type: Boolean, default: true },
  /** 语音入口模式：多选时点语音图标先弹菜单（互动式对话 / 语音转文字） */
  voiceModes: {
    type: Array as PropType<Array<'interactive' | 'transcribe'>>,
    default: () => ['transcribe'],
  },
  clearTitle: { type: String, default: '' },
  clearDisabled: { type: Boolean, default: false },
  clearLoading: { type: Boolean, default: false },
  uploadLoading: { type: Boolean, default: false },
  submitLoading: { type: Boolean, default: false },
  audioToTextLoading: { type: Boolean, default: false },
  isRecording: { type: Boolean, default: false },
  isInputBreathing: { type: Boolean, default: false },
  /** 流式生成中：发送按钮变为停止按钮 */
  streaming: { type: Boolean, default: false },
  /** 已发起停止、等待后端收口：按钮置灰并显示「正在停止…」 */
  stopping: { type: Boolean, default: false },
  /** 流式中是否允许发送（默认不允许，交由停止按钮） */
  allowSubmitWhileStreaming: { type: Boolean, default: false },
  /** 排队消息（服务端队列快照；为空时不渲染队列条） */
  queuedMessages: {
    type: Array as PropType<ChatQueueItem[]>,
    default: () => [],
  },
  queuePaused: { type: Boolean, default: false },
  queueClaiming: { type: Boolean, default: false },
  /** 会话有执行中的 run（即使队列已空也展示队列条状态） */
  queueActive: { type: Boolean, default: false },
  /** 正在执行的那条排队消息文本（跨端一致展示） */
  queuedActiveQuery: { type: String, default: '' },
  /**
   * 草稿本地持久化的槽位 key（不传则不启用草稿持久化）。
   *
   * 传了之后：挂载时自动从 localStorage 恢复未发送的草稿，输入时防抖写入，
   * 页面卸载前强制落盘。**刷新/关闭 App 后回来内容还在**（2026-12-01 用户反馈）。
   *
   * 每个入口传自己的 key（如 `home` / `conv:<id>` / `app:<id>`），互不覆盖。
   */
  draftKey: { type: String, default: '' },
  /** 草稿归属的会话 id（仅用于记录，便于排查） */
  draftConversationId: { type: String, default: '' },
})

const emit = defineEmits([
  'update:modelValue',
  'clear',
  'upload',
  'remove-image',
  'upload-audio',
  'remove-audio',
  'audio-file-change',
  'upload-video',
  'remove-video',
  'video-file-change',
  'start-record',
  'stop-record',
  'voice-interactive',
  'submit',
  'stop',
  'input',
  'keydown',
  'focus',
  'blur',
  'file-change',
  'remove-queued',
  'resume-queue',
])
const { t } = useI18n()

const isFocused = ref(false)
const isDragOver = ref(false)
// 上传图片入口的 <input type=file>：宿主（HomeView）通过 fileInputRefSetter 拿 ref
// 后调用 click() 打开文件框。此前组件里缺这个元素，ref 恒为 null → 点「上传图片」
// 不弹文件框（2026-11-26 QC 发现的断链）。
const fileInputRef = ref<HTMLInputElement | null>(null)
watch(
  fileInputRef,
  (element) => props.fileInputRefSetter?.(element),
  { immediate: true },
)

const onFileInputChange = (event: Event) => emit('file-change', event)

// 音频附件：与图片分开的 <input accept="audio/*">，宿主通过 setter 拿 ref 触发
const audioInputRef = ref<HTMLInputElement | null>(null)
watch(
  audioInputRef,
  (element) => props.audioInputRefSetter?.(element),
  { immediate: true },
)
const onAudioInputChange = (event: Event) => emit('audio-file-change', event)
const handleUploadAudio = () => emit('upload-audio')

// 视频附件：独立 input accept="video/*"
const videoInputRef = ref<HTMLInputElement | null>(null)
watch(
  videoInputRef,
  (element) => props.videoInputRefSetter?.(element),
  { immediate: true },
)
const onVideoInputChange = (event: Event) => emit('video-file-change', event)
const handleUploadVideo = () => emit('upload-video')
const audioFileName = (url: string) => {
  const clean = String(url || '').split('?')[0]
  const parts = clean.split('/')
  const name = parts[parts.length - 1] || String(url || '')
  try {
    return decodeURIComponent(name)
  } catch {
    return name
  }
}
const localTextareaRef = ref<HTMLTextAreaElement | null>(null)

const isCompact = computed(() => props.size === 'compact')
const canUploadImages = computed(() => props.showUploadButton && !props.uploadDisabled)
const resolvedPlaceholder = computed(() => props.placeholder || t('chat.composer.placeholder'))
const resolvedUploadDisabledTitle = computed(
  () => props.uploadDisabledTitle || t('chat.composer.uploadDisabled'),
)
const resolvedClearTitle = computed(() => props.clearTitle || t('chat.composer.clearConversation'))
const isStopMode = computed(() => props.streaming && !props.allowSubmitWhileStreaming)
/** 流式中允许发送：主按钮始终是发送，停止以次按钮并列保留（可中断/可插话）。 */
const showSendButton = computed(() => !isStopMode.value)
const showInlineStopButton = computed(
  () => props.streaming && props.allowSubmitWhileStreaming,
)
const canSubmit = computed(() => {
  // 流式中允许插话时，"本轮仍在执行"不再禁止发送（否则插话入口永远点不动）；
  // 是否真正发送由页面决定（弹「立即发送 / 排队等待」选择）。
  if (props.streaming && props.allowSubmitWhileStreaming) return true
  return isStopMode.value ? !props.stopping : !props.submitLoading
})
const stopLabel = computed(() =>
  props.stopping ? t('chat.composer.stopping') : t('chat.composer.stopResponse'),
)

const shellClass = computed(() => [
  'chat-composer__shell',
  {
    'chat-composer__shell--compact': isCompact.value,
    'chat-composer__shell--focused': isFocused.value,
    'chat-composer__shell--drag-over': isDragOver.value && canUploadImages.value,
    'chat-composer__shell--breathing': props.isInputBreathing,
  },
])

const iconSizeClass = computed(() => (isCompact.value ? 'h-4 w-4' : 'h-[18px] w-[18px]'))

const assignTextareaRef = (element: unknown) => {
  localTextareaRef.value = element as HTMLTextAreaElement | null
  props.textareaRefSetter?.(localTextareaRef.value)
}

const focusTextarea = () => {
  localTextareaRef.value?.focus()
}

const buildSyntheticFileChangeEvent = (file: File) => {
  return {
    target: {
      files: [file],
      value: '',
    },
  } as unknown as Event
}

const handleUpload = () => {
  if (!canUploadImages.value || props.uploadLoading) return
  emit('upload')
}

const handleDragOver = (event: DragEvent) => {
  if (!canUploadImages.value || props.uploadLoading) return
  const files = Array.from(event.dataTransfer?.files || [])
  if (files.length === 0) return
  if (!files.some((file) => file.type.startsWith('image/'))) return
  isDragOver.value = true
}

const handleDragLeave = () => {
  if (!canUploadImages.value || props.uploadLoading) return
  isDragOver.value = false
}

const handleDrop = (event: DragEvent) => {
  isDragOver.value = false
  if (!canUploadImages.value || props.uploadLoading) return

  const file = Array.from(event.dataTransfer?.files || []).find((item) =>
    item.type.startsWith('image/'),
  )
  if (!file) return

  emit('file-change', buildSyntheticFileChangeEvent(file))
}

// ---------- 草稿本地持久化（2026-12-01 用户反馈）----------
// 刷新/关闭 App 后未发送内容不丢。所有入口共用本组件，故在此统一实现；
// 入口只需传 draftKey（见 use-chat-draft.ts 的设计说明）。
/** 内部维护「待写草稿」writer 实例。用 let 而非 computed：
 *  computed 每次求值都会重建 writer，防抖计时器随之丢失，草稿写不进去。 */
let activeWriter: ReturnType<typeof createDraftWriter> | null = null
watch(
  () => props.draftKey,
  (key) => {
    // 切换草稿槽位（如切到另一个会话）：先把旧槽位的待写内容落盘
    if (activeWriter) {
      activeWriter.flush()
      activeWriter = null
    }
    activeWriter = key ? createDraftWriter(key, () => props.draftConversationId || undefined) : null
  },
  { immediate: true },
)

onMounted(() => {
  // 恢复：仅当父组件当前值为空时才注入，避免覆盖外部已设置的内容
  if (!props.draftKey || props.modelValue) return
  const restored = readDraft(props.draftKey)
  if (restored) emit('update:modelValue', restored)
})

// 页面刷新/关闭前强制落盘：防抖窗口内的最后几个字也不丢
const flushDraftOnUnload = () => {
  activeWriter?.flush()
}
if (typeof window !== 'undefined') {
  window.addEventListener('beforeunload', flushDraftOnUnload)
  window.addEventListener('pagehide', flushDraftOnUnload)
}
onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('beforeunload', flushDraftOnUnload)
    window.removeEventListener('pagehide', flushDraftOnUnload)
  }
  // 卸载时落盘（路由切换不丢）
  activeWriter?.flush()
})

const handleInput = (event: Event) => {
  const value = (event.target as HTMLTextAreaElement).value
  emit('update:modelValue', value)
  emit('input', event)
  activeWriter?.schedule(value)
}

/**
 * 父组件把内容清空时（发送成功 / 点清空按钮）同步清掉本地草稿。
 *
 * 为什么放在组件内而不是让 7 个入口各自调 `discardDraft`：
 * 各入口的清空点分散（HomeView 两处、MyAppChatPanel 三处…），漏一处就会
 * 出现「已发出的内容还留在草稿里，刷新后又变回输入框」的幽灵输入。
 * 在这里统一监听 `modelValue → ''` 是唯一可靠收敛点。
 */
watch(
  () => props.modelValue,
  (value) => {
    if (!activeWriter) return
    if (String(value ?? '').trim()) return
    // 变空：取消待写任务并清槽，防止防抖回调把旧内容写回来
    activeWriter.cancel()
    clearDraft(props.draftKey)
  },
)

/**
 * 发送成功后清空草稿（供父组件在消息真正发出后调用）。
 *
 * 为什么必须单独暴露：`handleInput` 的防抖写入可能还在路上，
 * 若直接 `clearDraft` 会被延迟写入又写回来（草稿复活）。所以先 `cancel` 再清。
 */
const discardDraft = () => {
  if (!activeWriter) return
  activeWriter.cancel()
  clearDraft(props.draftKey)
}
defineExpose({ discardDraft, flushDraft: () => activeWriter?.flush() })

const handleFocus = (event: FocusEvent) => {
  isFocused.value = true
  emit('focus', event)
}

const handleBlur = (event: FocusEvent) => {
  isFocused.value = false
  emit('blur', event)
}
</script>

<template>
  <div class="chat-composer" data-test="chat-composer">
    <div
      :class="shellClass"
      @click="focusTextarea"
      @dragenter.prevent="handleDragOver"
      @dragover.prevent="handleDragOver"
      @dragleave.prevent="handleDragLeave"
      @drop.prevent="handleDrop"
    >
      <!-- 排队消息（服务端队列，多端一致） -->
      <ChatQueueBar
        v-if="queuedMessages.length > 0 || queueActive"
        :items="queuedMessages"
        :paused="queuePaused"
        :claiming="queueClaiming"
        :active="queueActive"
        :active-query="queuedActiveQuery"
        @remove="$emit('remove-queued', $event)"
        @resume="$emit('resume-queue')"
      />

      <!-- 附件预览（图片缩略图 + 移除） -->
      <div
        v-if="showImagePreviews && imageUrls.length > 0"
        class="chat-composer__attachments"
      >
        <div
          v-for="(imageUrl, index) in imageUrls"
          :key="`${imageUrl}-${index}`"
          class="chat-composer__attachment"
        >
          <img :src="imageUrl" alt="" />
          <button
            type="button"
            class="chat-composer__attachment-remove"
            :title="t('chat.composer.removeImage')"
            @click.stop="$emit('remove-image', index)"
          >
            <svg class="h-3 w-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.2" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>
      </div>

      <!-- 音频附件（只展示文件名；转写在记忆写入时做） -->
      <div v-if="audioUrls.length > 0" class="chat-composer__attachments">
        <div
          v-for="(audioUrl, index) in audioUrls"
          :key="`${audioUrl}-${index}`"
          class="chat-composer__attachment chat-composer__attachment--audio"
        >
          <span class="chat-composer__audio-name" :title="audioUrl">
            {{ audioFileName(audioUrl) }}
          </span>
          <button
            type="button"
            class="chat-composer__attachment-remove"
            :title="t('chat.composer.removeAudio')"
            @click.stop="$emit('remove-audio', index)"
          >
            <svg class="h-3 w-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.2" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>
      </div>

      <!-- 视频附件（只展示文件名；抽帧/转写发生在记忆写入） -->
      <div v-if="videoUrls.length > 0" class="chat-composer__attachments">
        <div
          v-for="(videoUrl, index) in videoUrls"
          :key="`${videoUrl}-${index}`"
          class="chat-composer__attachment chat-composer__attachment--audio"
        >
          <span class="chat-composer__audio-name" :title="videoUrl">
            {{ audioFileName(videoUrl) }}
          </span>
          <button
            type="button"
            class="chat-composer__attachment-remove"
            :title="t('chat.composer.removeVideo')"
            @click.stop="$emit('remove-video', index)"
          >
            <svg class="h-3 w-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.2" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>
      </div>

      <!-- 文本域 -->
      <textarea
        :ref="assignTextareaRef"
        :value="modelValue"
        rows="1"
        class="chat-composer__textarea"
        :placeholder="resolvedPlaceholder"
        @input="handleInput"
        @keydown="$emit('keydown', $event)"
        @focus="handleFocus"
        @blur="handleBlur"
      />

      <!-- 工具行：左（上传 / 语音 / 清空）· 右（发送 / 停止） -->
      <div class="chat-composer__toolbar">
        <div class="chat-composer__toolbar-group">
          <button
            v-if="showUploadButton"
            type="button"
            :disabled="uploadLoading || uploadDisabled"
            :title="uploadDisabled ? resolvedUploadDisabledTitle : t('chat.composer.uploadImage')"
            :aria-label="t('chat.composer.uploadImage')"
            class="chat-composer__icon-btn"
            @click.stop="handleUpload"
          >
            <svg
              v-if="!uploadLoading"
              :class="iconSizeClass"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4" />
            </svg>
            <svg v-else :class="[iconSizeClass, 'animate-spin']" viewBox="0 0 24 24" fill="none">
              <circle class="opacity-25" cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2" />
              <path class="opacity-90" d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
            </svg>
          </button>

          <!-- 音频附件入口：上传后会随消息提交 audio_urls，记忆写入时 ASR 转写 -->
          <button
            v-if="showUploadButton"
            type="button"
            :disabled="audioUploadLoading || uploadDisabled"
            :title="uploadDisabled ? resolvedUploadDisabledTitle : t('chat.composer.uploadAudio')"
            :aria-label="t('chat.composer.uploadAudio')"
            class="chat-composer__icon-btn"
            data-test="chat-composer-upload-audio"
            @click.stop="handleUploadAudio"
          >
            <svg
              v-if="!audioUploadLoading"
              :class="iconSizeClass"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 18.5a3.5 3.5 0 0 0 3.5-3.5V6a3.5 3.5 0 1 0-7 0v9a3.5 3.5 0 0 0 3.5 3.5Zm7-3.5a7 7 0 0 1-14 0M12 18.5V22" />
            </svg>
            <svg v-else :class="[iconSizeClass, 'animate-spin']" viewBox="0 0 24 24" fill="none">
              <circle class="opacity-25" cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2" />
              <path class="opacity-90" d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
            </svg>
          </button>

          <!-- 视频附件入口：上传后随消息提交 video_urls，记忆写入时抽帧/抽音轨 -->
          <button
            v-if="showUploadButton"
            type="button"
            :disabled="videoUploadLoading || uploadDisabled"
            :title="uploadDisabled ? resolvedUploadDisabledTitle : t('chat.composer.uploadVideo')"
            :aria-label="t('chat.composer.uploadVideo')"
            class="chat-composer__icon-btn"
            data-test="chat-composer-upload-video"
            @click.stop="handleUploadVideo"
          >
            <svg
              v-if="!videoUploadLoading"
              :class="iconSizeClass"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 10.5 21 6v12l-6-4.5M3 7.5A1.5 1.5 0 0 1 4.5 6h8.25A1.5 1.5 0 0 1 14.25 7.5v9a1.5 1.5 0 0 1-1.5 1.5H4.5A1.5 1.5 0 0 1 3 16.5v-9Z" />
            </svg>
            <svg v-else :class="[iconSizeClass, 'animate-spin']" viewBox="0 0 24 24" fill="none">
              <circle class="opacity-25" cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2" />
              <path class="opacity-90" d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
            </svg>
          </button>

          <a-dropdown
            v-if="showVoiceButton && !audioToTextLoading && !isRecording && voiceModes.length > 1"
            position="tr"
            trigger="click"
          >
            <button
              type="button"
              class="chat-composer__icon-btn"
              :title="t('chat.composer.voiceEntry')"
              :aria-label="t('chat.composer.voiceEntry')"
            >
              <svg :class="iconSizeClass" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <rect x="9" y="3" width="6" height="11" rx="3" stroke-width="1.9" />
                <path
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  stroke-width="1.9"
                  d="M6 10.5v1a6 6 0 0 0 12 0v-1M12 17.5V21M8.5 21h7"
                />
              </svg>
            </button>
            <template #content>
              <a-doption v-if="voiceModes.includes('interactive')" @click="$emit('voice-interactive')">
                {{ t('chat.composer.voiceInteractive') }}
              </a-doption>
              <a-doption v-if="voiceModes.includes('transcribe')" @click="$emit('start-record')">
                {{ t('chat.composer.voiceTranscribe') }}
              </a-doption>
            </template>
          </a-dropdown>
          <button
            v-else-if="showVoiceButton && !audioToTextLoading && !isRecording"
            type="button"
            class="chat-composer__icon-btn"
            :title="t('chat.composer.startRecord')"
            @click.stop="$emit('start-record')"
          >
            <svg :class="iconSizeClass" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <rect x="9" y="3" width="6" height="11" rx="3" stroke-width="1.9" />
              <path
                stroke-linecap="round"
                stroke-linejoin="round"
                stroke-width="1.9"
                d="M6 10.5v1a6 6 0 0 0 12 0v-1M12 17.5V21M8.5 21h7"
              />
            </svg>
          </button>
          <button
            v-else-if="showVoiceButton && isRecording"
            type="button"
            class="chat-composer__icon-btn chat-composer__icon-btn--recording"
            :title="t('chat.composer.stopRecord')"
            @click.stop="$emit('stop-record')"
          >
            <svg :class="iconSizeClass" fill="currentColor" viewBox="0 0 24 24">
              <path d="M6 4h12v12H6z" />
            </svg>
          </button>
          <button
            v-else-if="showVoiceButton"
            type="button"
            disabled
            class="chat-composer__icon-btn"
            :title="t('chat.composer.transcribing')"
          >
            <svg :class="[iconSizeClass, 'animate-spin']" viewBox="0 0 24 24" fill="none">
              <circle class="opacity-25" cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2" />
              <path class="opacity-90" d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
            </svg>
          </button>

          <button
            v-if="showClearButton"
            type="button"
            :disabled="clearDisabled || clearLoading"
            class="chat-composer__icon-btn"
            :title="resolvedClearTitle"
            @click.stop="$emit('clear')"
          >
            <svg
              v-if="!clearLoading"
              :class="iconSizeClass"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                stroke-linecap="round"
                stroke-linejoin="round"
                stroke-width="1.9"
                d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"
              />
            </svg>
            <svg v-else :class="[iconSizeClass, 'animate-spin']" viewBox="0 0 24 24" fill="none">
              <circle class="opacity-25" cx="12" cy="12" r="9" stroke="currentColor" stroke-width="2" />
              <path class="opacity-90" d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" stroke-width="2" stroke-linecap="round" />
            </svg>
          </button>
        </div>

        <div class="chat-composer__toolbar-group">
          <!-- 流式中允许发送时，停止降为次按钮，发送主按钮保留（可插话/可打断） -->
          <button
            v-if="showInlineStopButton"
            type="button"
            :disabled="stopping"
            class="chat-composer__submit-btn chat-composer__submit-btn--stop chat-composer__submit-btn--inline"
            :title="stopLabel"
            :aria-label="stopLabel"
            data-test="chat-composer-stop"
            @click.stop="emit('stop')"
          >
            <svg :class="iconSizeClass" fill="currentColor" viewBox="0 0 24 24">
              <rect x="6.5" y="6.5" width="11" height="11" rx="2" />
            </svg>
          </button>
          <button
            v-if="showSendButton"
            type="button"
            :disabled="!canSubmit"
            class="chat-composer__submit-btn"
            :title="t('chat.composer.sendMessage')"
            :aria-label="t('chat.composer.sendMessage')"
            data-test="chat-composer-send"
            @click.stop="emit('submit')"
          >
            <svg :class="iconSizeClass" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.1" d="M12 19V5m0 0l-6 6m6-6l6 6" />
            </svg>
          </button>
          <button
            v-else
            type="button"
            :disabled="!canSubmit"
            class="chat-composer__submit-btn chat-composer__submit-btn--stop"
            :title="stopLabel"
            :aria-label="stopLabel"
            data-test="chat-composer-stop"
            @click.stop="emit('stop')"
          >
            <svg :class="iconSizeClass" fill="currentColor" viewBox="0 0 24 24">
              <rect x="6.5" y="6.5" width="11" height="11" rx="2" />
            </svg>
          </button>
        </div>
      </div>
    </div>

    <!-- 上传图片入口（隐藏）：由宿主 triggerFileInput() 触发 click -->
    <input
      ref="fileInputRef"
      type="file"
      accept="image/*"
      class="chat-composer__file"
      @change="onFileInputChange"
    />

    <!-- 上传视频入口（隐藏）：由宿主 triggerVideoInput() 触发 click -->
    <input
      ref="videoInputRef"
      type="file"
      accept="video/*"
      class="chat-composer__file"
      data-test="chat-composer-video-input"
      @change="onVideoInputChange"
    />

    <!-- 上传音频入口（隐藏）：由宿主 triggerAudioInput() 触发 click -->
    <input
      ref="audioInputRef"
      type="file"
      accept="audio/*"
      class="chat-composer__file"
      data-test="chat-composer-audio-input"
      @change="onAudioInputChange"
    />
  </div>
</template>

<style scoped>
.chat-composer {
  width: 100%;
  min-width: 0;
}

.chat-composer__shell {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--aicss-border-strong);
  border-radius: 14px;
  background: var(--aicss-surface);
  transition: border-color 0.16s ease, box-shadow 0.16s ease;
}

.chat-composer__shell--compact {
  padding: 8px 10px;
  gap: 6px;
  border-radius: 12px;
}

.chat-composer__shell--focused {
  border-color: var(--aicss-accent);
  box-shadow: 0 0 0 3px var(--aicss-accent-soft);
}

.chat-composer__shell--drag-over {
  border-color: var(--aicss-accent);
  background: var(--aicss-accent-soft);
}

.chat-composer__shell--breathing {
  animation: chat-composer-breathe 2.4s ease-in-out infinite;
}

.chat-composer__attachments {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.chat-composer__attachment {
  position: relative;
  width: 44px;
  height: 44px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm, 8px);
  overflow: hidden;
  background: var(--aicss-surface-2);
}

.chat-composer__attachment img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

/* 音频附件只展示文件名：不做波形预览，避免为首屏引入解码库 */
.chat-composer__attachment--audio {
  width: auto;
  max-width: 220px;
  height: 32px;
  padding: 0 26px 0 10px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.chat-composer__audio-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--aicss-text);
}

.chat-composer__attachment-remove {
  position: absolute;
  top: 2px;
  right: 2px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  padding: 0;
  border: none;
  border-radius: 50%;
  background: color-mix(in srgb, var(--aicss-bg) 78%, transparent);
  color: var(--aicss-text);
  cursor: pointer;
}

.chat-composer__attachment-remove:hover {
  background: var(--aicss-danger);
  color: var(--aicss-surface);
}

.chat-composer__file {
  display: none;
}

.chat-composer__textarea {
  width: 100%;
  min-width: 0;
  max-height: 180px;
  margin: 0;
  padding: 2px 2px 0;
  border: 0;
  background: transparent;
  color: var(--aicss-text);
  font-family: inherit;
  font-size: 14px;
  line-height: 1.6;
  resize: none;
  outline: none;
  caret-color: var(--aicss-accent);
  overflow-y: auto;
  overscroll-behavior: contain;
  field-sizing: content;
}

.chat-composer__shell--compact .chat-composer__textarea {
  max-height: 120px;
  font-size: 13.5px;
}

.chat-composer__textarea::placeholder {
  color: var(--aicss-muted);
}

.chat-composer__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}

.chat-composer__toolbar-group {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
}

.chat-composer__icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  padding: 0;
  border: none;
  border-radius: 9px;
  background: transparent;
  color: var(--aicss-muted);
  cursor: pointer;
  transition: background 0.16s ease, color 0.16s ease;
}

.chat-composer__icon-btn:hover:not(:disabled) {
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
}

.chat-composer__icon-btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.chat-composer__icon-btn--recording {
  color: var(--aicss-danger);
  animation: chat-composer-recording 1.2s ease-in-out infinite;
}

.chat-composer__submit-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  padding: 0;
  border: none;
  border-radius: 10px;
  background: var(--aicss-accent);
  color: var(--aicss-surface);
  cursor: pointer;
  transition: background 0.16s ease, opacity 0.16s ease;
}

.chat-composer__submit-btn:hover:not(:disabled) {
  background: color-mix(in srgb, var(--aicss-accent) 86%, var(--aicss-text));
}

.chat-composer__submit-btn:disabled {
  opacity: 0.45;
  cursor: default;
}

.chat-composer__submit-btn--stop {
  background: var(--aicss-danger);
}

.chat-composer__submit-btn--stop:hover:not(:disabled) {
  background: color-mix(in srgb, var(--aicss-danger) 86%, var(--aicss-text));
}

/* 流式中并列的次按钮：淡底红字，避免与主发送按钮抢视觉 */
.chat-composer__submit-btn--stop.chat-composer__submit-btn--inline {
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
}

.chat-composer__submit-btn--stop.chat-composer__submit-btn--inline:hover:not(:disabled) {
  background: color-mix(in srgb, var(--aicss-danger-soft) 70%, var(--aicss-danger));
}

@keyframes chat-composer-breathe {
  0%,
  100% {
    box-shadow: 0 0 0 0 var(--aicss-accent-soft);
  }
  50% {
    box-shadow: 0 0 0 4px var(--aicss-accent-soft);
  }
}

@keyframes chat-composer-recording {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.45;
  }
}

@media (prefers-reduced-motion: reduce) {
  .chat-composer__shell--breathing,
  .chat-composer__icon-btn--recording {
    animation: none;
  }
}
</style>
