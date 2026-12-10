<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch, type PropType } from 'vue'
import { Message } from '@arco-design/web-vue'
import { saveArtifact } from '@/shared/utils/download-artifact'
import { useI18n } from 'vue-i18n'
import { formatDuration } from '@/shared/utils/duration'
import { useLiveElapsedSeconds } from '@/shared/hooks/use-live-elapsed-seconds'
import DotFlashing from '@/shared/components/DotFlashing.vue'
import { useAudioPlayer } from '@/shared/hooks/use-audio'
import { copyTextToClipboard } from '@/shared/utils/clipboard'
import { toSafeResourceHref } from '@/shared/utils/safe-url'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import {
  mergeChatArtifacts,
  normalizeChatOutputParts,
  type ChatArtifact,
  type ChatOutputPart,
} from '@/shared/views/chat-output'
import AgentThought from './AgentThought.vue'
import ChatImageGallery from './ChatImageGallery.vue'
import ChatVideoGallery from './ChatVideoGallery.vue'
import { useArtifactBackfillStore } from '@/shared/stores/artifact-backfill'
import { privacyEnabled } from '@/shared/stores/privacy'
import { containsSensitiveText, maskSensitiveText } from '@/shared/utils/sensitive-text'
import PrivacyPinDialog from '@/shared/components/PrivacyPinDialog.vue'
import FeedbackRatingCard from '@/shared/components/FeedbackRatingCard.vue'
import { openWorkbench } from '@/shared/views/workbench'

/** 产物卡片「预览」：优先交给调用方的预览器（移动端弹窗）；缺省打开桌面工作台。 */
const openArtifactPreview = (part: { name?: string; url?: string; extension?: string }) => {
  // 产物地址同样走安全白名单：非 http(s)/站内路径不交给预览器
  const url = toSafeResourceHref(part.url)
  if (!url) return
  if (props.artifact_preview) {
    props.artifact_preview({
      name: String(part.name || ''),
      url,
      extension: String(part.extension || ''),
    })
    return
  }
  openWorkbench({
    type: 'file',
    url,
    name: String(part.name || ''),
    extension: String(part.extension || ''),
  })
}
import DeepAgentTimeline from './DeepAgentTimeline.vue'
import DeepThinkingPanel from './DeepThinkingPanel.vue'
import ChatProgressCards from './chat/ChatProgressCards.vue'
import AiThinkingState from './ai-chat-ui/AiThinkingState.vue'
import AiStreamingText from './ai-chat-ui/AiStreamingText.vue'
import { QueueEvent } from '@/shared/config'
import { getActivePinia } from 'pinia'
import 'highlight.js/styles/github.css'


/** 下载产物：桌面端弹「另存为」直接存本机；Web 端保证使用可读文件名。 */
const downloadingKey = ref('')
const downloadArtifactPart = async (part: { key?: string; name?: string; url?: string }) => {
  const key = String(part.key || part.url || '')
  if (!part.url || downloadingKey.value === key) return
  downloadingKey.value = key
  const loading = Message.loading({
    content: t('chat.deepTimeline.downloadingAttachment'),
    duration: 0,
  })
  try {
    const result = await saveArtifact(part.url, part.name)
    loading.close()
    if (!result.ok) {
      Message.error(
        t('chat.deepTimeline.downloadAttachmentFailed', {
          reason: result.error || 'unknown',
        }),
      )
      return
    }
    if (result.cancelled) return
    if (result.path) {
      Message.success(t('chat.deepTimeline.downloadSavedTo', { path: result.path }))
    } else if (result.method === 'picker') {
      Message.success(t('chat.deepTimeline.downloadSaved'))
    } else {
      Message.success(t('chat.deepTimeline.downloadStarted'))
    }
  } finally {
    loading.close()
    downloadingKey.value = ''
  }
}

const {
  messageAudioLoading,
  thoughtAudioLoading,
  isPlaying,
  activeMessageId,
  activeThoughtId,
  activeStreamType,
  startAudioStream,
  startTextAudioStream,
  stopAudioStream,
} = useAudioPlayer()


// 1.定义自定义组件所需数据
const props = defineProps({
  app: {
    type: Object,
    default: () => {
      return {}
    },
    required: true,
  },
  enable_text_to_speech: { type: Boolean, default: false, required: false },
  message_id: { type: String, default: '', required: false },
  // 反馈接口需要会话归属；缺失时（公开预览等无登录场景）不展示赞/踩
  conversation_id: { type: String, default: '', required: false },
  // 是否展示评价卡片：默认不展示，由父组件给「最新一条」显式传 true
  // （历史消息不再保留卡片；移动端等入口未传时不显示，避免铺满）
  regenerable: {
    type: Boolean,
    default: false,
  },
  show_feedback: { type: Boolean, default: false, required: false },
  // 当前账号对该条消息的已有评价（历史消息回显）
  feedback: { type: Object as PropType<Record<string, unknown> | null>, default: null, required: false },
  answer: { type: String, default: '', required: true },
  answer_parts: {
    type: Array as PropType<Array<Record<string, unknown>>>,
    default: () => [],
    required: false,
  },
  artifacts: {
    type: Array as PropType<Array<Record<string, unknown>>>,
    default: () => [],
    required: false,
  },
  loading: { type: Boolean, default: false, required: false },
  // 用户点了「停止」或流被中断：消息可能停在半句，需要终态标记，
  // 否则用户分不清「已完成 / 被停止 / 出错了」（2026-11-24 I-014）。
  stopped: { type: Boolean, default: false, required: false },
  latency: { type: Number, default: 0, required: false },
  total_token_count: { type: Number, default: 0, required: false },
  // 本条消息的算力消耗（-1 = 无数据不显示）。2026-10-07 起替代旧「X Tokens」展示。
  credits: { type: Number, default: -1, required: false },
  agent_thoughts: {
    type: Array as PropType<Array<Record<string, unknown>>>,
    default: () => [],
    required: true,
  },
  suggested_questions: { type: Array as PropType<string[]>, default: () => [], required: false },
  message_class: { type: String, default: '!bg-gray-100', required: false },
  agent_thought_variant: { type: String as PropType<'sidebar' | 'inline'>, default: 'sidebar', required: false },
  show_agent_thought: { type: Boolean, default: true, required: false },
  agent_thought_default_visible: { type: Boolean, default: false, required: false },
  agent_thought_follow_latest: { type: Boolean, default: false, required: false },
  always_show_actions: { type: Boolean, default: false, required: false },
  audio_stream_id: { type: String, default: '', required: false },
  invoke_from: { type: String, default: '', required: false },
  // 用户面默认隐藏技术细节（CoT / 英文工具名 / 工具参数 / 原始结果）：用户只看任务进度叙述。
  // 管理端调试面（如 PreviewDebugChat 的 adminMode）显式传 true。
  show_technical_details: { type: Boolean, default: false, required: false },
  // 产物预览接管：移动端传自己的弹窗预览；不传保持桌面工作台行为
  artifact_preview: {
    type: Function as PropType<
      (part: { name: string; url: string; extension: string }) => void
    >,
    default: undefined,
    required: false,
  },
  // 任务详情抽屉宽度：移动端传 100vw，桌面缺省 560
  progress_drawer_width: {
    type: [Number, String] as PropType<number | string>,
    default: 560,
    required: false,
  },
})
const emits = defineEmits(['selectSuggestedQuestion', 'regenerate'])
const { t } = useI18n()
// Pinia 可能尚未安装（组件被独立挂载时，如部分单测）；缺失时退化为「无回填产物」，
// 而不是让整个消息组件挂掉——回填是增强能力，不该成为渲染的硬依赖。
const artifactBackfillStore = getActivePinia() ? useArtifactBackfillStore() : null
const backfilledArtifacts = computed(() => {
  return artifactBackfillStore?.artifactsForMessage(props.message_id) || []
})
const normalizedArtifacts = computed(() => {
  return mergeChatArtifacts(
    [],
    [...(props.artifacts || []), ...backfilledArtifacts.value],
  ) as ChatArtifact[]
})
const resolvedAnswerParts = computed(() => {
  return normalizeChatOutputParts(props.answer_parts, props.answer, normalizedArtifacts.value) as ChatOutputPart[]
})
const renderedTextParts = ref<Array<{ key: string, text: string }>>([])
/** 完成卡摘要：最终回答首段（去空白 + 截断），不含工具细节 */
const answerSummary = computed(() => {
  const text = renderedTextParts.value
    .map((part) => part.text)
    .join(' ')
    .replace(/\s+/g, ' ')
    .trim()
  if (!text) return ''
  return text.length > 120 ? `${text.slice(0, 120)}…` : text
})
const revealedSensitive = ref(false)
const showPrivacyDialog = ref(false)
const hasSensitiveContent = computed(() =>
  privacyEnabled.value
  && resolvedAnswerParts.value.some(
    (part) => part.type === 'text' && containsSensitiveText(part.text),
  ),
)
let renderRafId: number | null = null

const computeRenderedTextParts = () => {
  return resolvedAnswerParts.value
    .filter((part): part is Extract<ChatOutputPart, { type: 'text' }> => part.type === 'text')
    .map((part, index) => {
      const text = privacyEnabled.value && !revealedSensitive.value
        ? maskSensitiveText(part.text)
        : part.text
      return {
        key: `text-${index}`,
        text,
      }
    })
}

// 渲染节流：用 requestAnimationFrame 合并多次 SSE 事件为单帧渲染
// 真流式模式下每个 LLM token 都会触发 resolvedAnswerParts 变化，
// 不节流会导致每个 token 都全量重算 markdown（含语法高亮），造成严重闪烁。
// 但**非流式（loading=false）时必须同步渲染**：后台标签页 / 窗口失焦时浏览器会
// 暂停或大幅节流 rAF，历史消息与刚完成的回答会一直空白（实测预览页回答不显示）。
watch(
  () => [resolvedAnswerParts.value, revealedSensitive.value, privacyEnabled.value, props.loading],
  () => {
    if (!props.loading) {
      if (renderRafId !== null) {
        cancelAnimationFrame(renderRafId)
        renderRafId = null
      }
      renderedTextParts.value = computeRenderedTextParts()
      return
    }
    if (renderRafId !== null) return
    renderRafId = requestAnimationFrame(() => {
      renderRafId = null
      renderedTextParts.value = computeRenderedTextParts()
    })
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  if (renderRafId !== null) {
    cancelAnimationFrame(renderRafId)
    renderRafId = null
  }
})
const galleryImages = computed(() => {
  const images: Array<{ name: string, url: string, mime_type?: string, extension?: string }> = []
  const seenUrls = new Set<string>()

  for (const part of resolvedAnswerParts.value) {
    if (part.type !== 'image')
      continue
    const url = String(part.url || '').trim()
    if (!url || seenUrls.has(url))
      continue
    seenUrls.add(url)
    images.push({
      name: part.name || '',
      url,
      mime_type: part.mime_type,
      extension: part.extension,
    })
  }

  return images
})
const galleryTitle = computed(() => {
  const images = galleryImages.value
  if (images.length > 0 && images.every(image => /截图|screenshot/i.test(image.name))) {
    return t('chat.gallery.screenshots')
  }
  return t('chat.gallery.generatedImages')
})
const renderedArtifactParts = computed(() => {
  return resolvedAnswerParts.value
    .filter((part): part is Extract<ChatOutputPart, { type: 'artifact' }> => part.type === 'artifact')
    .map((part, index) => ({
      key: `artifact-${index}`,
      name: part.name,
      url: part.url,
      mime_type: part.mime_type,
      extension: part.extension,
      size: part.size,
    }))
})
/**
 * 成片（视频）产物：单独成组，用内联播放器渲染而非「下载附件」。
 *
 * 与图片分组同理去重——同一产物可能同时来自实时流与完成回填两条通道。
 */
const galleryVideos = computed(() => {
  const videos: Array<{ name?: string, url: string, mime_type?: string, extension?: string }> = []
  const seenUrls = new Set<string>()

  for (const part of resolvedAnswerParts.value) {
    if (part.type !== 'video')
      continue
    const url = String(part.url || '').trim()
    if (!url || seenUrls.has(url))
      continue
    seenUrls.add(url)
    videos.push({
      name: part.name || '',
      url,
      mime_type: part.mime_type,
      extension: part.extension,
    })
  }

  return videos
})
const hasRenderableAnswer = computed(() => {
  return renderedTextParts.value.length > 0
    || galleryImages.value.length > 0
    || galleryVideos.value.length > 0
    || renderedArtifactParts.value.length > 0
})
const hasThoughtContent = computed(() => {
  return Array.isArray(props.agent_thoughts) && props.agent_thoughts.length > 0
})
const avatarText = computed(() => {
  return String(props.app?.avatar_text || '').trim()
})

const deepTimelineThoughts = computed(() => {
  return props.agent_thoughts.filter((t: Record<string, unknown>) =>
    [
      QueueEvent.deepStep,
      QueueEvent.deepComplete,
      QueueEvent.deepArtifactCreated,
    ].includes(String(t.event ?? '')),
  ) as Record<string, unknown>[]
})

/** 用户面任务进度事件（口语化步骤 / 智能体卡片明细），装配逻辑见 chat-progress.ts */
const taskProgressThoughts = computed(() => {
  return props.agent_thoughts.filter(
    (t: Record<string, unknown>) => String(t.event ?? '') === QueueEvent.agentProgress,
  ) as Record<string, unknown>[]
})

/** 当前正在执行的步骤文案（供"正在思考"角标显示，解决长时间执行时用户不知道在干什么）。

    取最后一条 agent_progress 的口语化摘要（tool_label / narration.summary / thought），
    截断到 24 字；没有进度事件时返回空串，角标退回纯"正在思考"。
    2026-11-22 用户反馈：精剪任务跑了 5 分钟，界面只有"小钰正在思考中"，
    完全看不出是在下载素材、分析画面还是渲染。
 */
const latestProgressLabel = computed(() => {
  const progress = taskProgressThoughts.value
  for (let i = progress.length - 1; i >= 0; i -= 1) {
    const item = progress[i] as Record<string, unknown>
    const narration = (item.narration || {}) as Record<string, unknown>
    const label = String(
      item.tool_label || narration.tool_label || narration.summary || item.thought || '',
    ).trim()
    if (label) return label.length > 24 ? `${label.slice(0, 24)}…` : label
  }
  return ''
})

/** 兼容旧版 deep_thinking 文本事件 */
const legacyDeepThinkingThought = computed(() => {
  return props.agent_thoughts.find(
    (t: Record<string, unknown>) => t.event === QueueEvent.deepThinking,
  ) as Record<string, unknown> | undefined
})

const fallbackAudioId = computed(() => {
  return `answer-audio:${props.app?.name || 'assistant'}`
})
const currentAudioStreamId = computed(() => {
  return props.audio_stream_id || fallbackAudioId.value
})

const actionIconClass = computed(() => {
  if (props.always_show_actions) {
    return 'text-gray-400 cursor-pointer hover:text-gray-700'
  }
  return 'text-gray-400 cursor-pointer hover:text-gray-700 opacity-0 group-hover:opacity-100 transition-opacity pointer-events-none group-hover:pointer-events-auto'
})

const isCurrentPlaying = computed(() => {
  if (props.message_id) {
    return (
      isPlaying.value &&
      activeStreamType.value === 'message' &&
      activeMessageId.value === props.message_id
    )
  }
  return (
    isPlaying.value &&
    activeStreamType.value === 'thought' &&
    activeThoughtId.value === currentAudioStreamId.value
  )
})

const isCurrentLoading = computed(() => {
  if (props.message_id) {
    return (
      messageAudioLoading.value &&
      activeStreamType.value === 'message' &&
      activeMessageId.value === props.message_id
    )
  }
  return (
    thoughtAudioLoading.value &&
    activeStreamType.value === 'thought' &&
    activeThoughtId.value === currentAudioStreamId.value
  )
})

const canShowAudioPlay = computed(() => {
  if (!props.enable_text_to_speech) return false
  if (props.loading) return false
  return props.answer.trim() !== ''
})

const shouldRenderAudioAction = computed(() => {
  if (!props.enable_text_to_speech) return false
  return isCurrentLoading.value || isCurrentPlaying.value || canShowAudioPlay.value
})

const safeLatency = computed(() => {
  const value = Number(props.latency)
  return Number.isFinite(value) && value >= 0 ? value : 0
})

/** 进行中实时秒表（loading 期间每秒走表）；完成后展示切回服务端权威 latency。 */
const liveElapsedSeconds = useLiveElapsedSeconds(() => props.loading)

/**
 * 思考角标文案：只显示阶段标签（「正在思考 · 查看知识库素材」）。
 *
 * 不在这里重复计时：消息底部已有同一个实时秒表（loading 时走表、完成后切服务端
 * 权威耗时），角标再放一个会同时出现两个计时器（2026-11-24 用户反馈）。
 */
const thinkingLabel = computed(() =>
  latestProgressLabel.value
    ? `${t('chat.progress.thinking')} · ${latestProgressLabel.value}`
    : t('chat.progress.thinking'),
)


const handlePlayAudio = async () => {
  if (props.message_id) {
    await startAudioStream(props.message_id)
    return
  }

  const answer = props.answer.trim()
  if (!answer) return
  await startTextAudioStream(answer, '', currentAudioStreamId.value)
}

const handleStopAudio = () => {
  stopAudioStream()
}

const handleCopyAnswer = async () => {
  if (!props.answer) return
  // 按真实结果提示：此前无论成功失败都弹「已复制」，组件窗口（file:// 非安全上下文）
  // 里复制实际失败时用户会以为复制成功（2026-11-22 实测反馈）。
  const ok = await copyTextToClipboard(props.answer)
  if (ok) {
    Message.success(t('chat.messages.aiCopied'))
  } else {
    Message.error(t('chat.messages.copyFailed'))
  }
}

/** 产物下载链接白名单：只允许 http(s) 与站内路径，其余不渲染为可点击链接。 */
const safeArtifactHref = (url?: string) => toSafeResourceHref(url)
</script>

<template>
  <div class="flex max-w-full min-w-0 gap-2 group">
    <!-- 左侧图标 -->
    <a-avatar
      v-if="avatarText"
      :size="28"
      class="shrink-0 text-xs bg-brand"
    >
      {{ avatarText }}
    </a-avatar>
    <a-avatar v-else-if="props.app?.icon" :size="28" shape="circle" class="shrink-0" :image-url="props.app?.icon" />
    <a-avatar v-else :size="28" shape="circle" class="shrink-0 bg-brand">
      <icon-apps />
    </a-avatar>
    <!-- 右侧名称与消息 -->
    <div class="flex-1 min-w-0 max-w-full flex flex-col items-start gap-2">
      <!-- 身份行：小头像 + 名称（对齐 ZCode：助手消息无气泡，身份信息轻量） -->
      <div class="chat-ai-message__identity">
        <div class="chat-ai-message__name">{{ props.app?.name }}</div>
        <a-tag
          v-if="props.invoke_from === 'schedule'"
          size="small"
          color="orange"
          class="!mr-0"
        >
          {{ t('chat.schedules.task') }}
        </a-tag>
      </div>
      <!-- 深度思考面板（在推理步骤之前单独展示） -->
      <deep-agent-timeline
        v-if="props.show_technical_details && deepTimelineThoughts.length > 0"
        :thoughts="deepTimelineThoughts"
        :loading="props.loading"
      />
      <deep-thinking-panel
        v-else-if="props.show_technical_details && legacyDeepThinkingThought"
        :thought="String(legacyDeepThinkingThought.thought ?? '')"
        :latency="Number(legacyDeepThinkingThought.latency ?? 0)"
        :loading="props.loading"
      />
      <!-- 推理步骤 -->
      <agent-thought
        v-if="props.show_technical_details && props.show_agent_thought"
        :agent_thoughts="props.agent_thoughts"
        :loading="props.loading"
        :message_id="props.message_id"
        :variant="props.agent_thought_variant"
        :default_visible="props.agent_thought_default_visible"
        :follow_latest_thought="props.agent_thought_follow_latest"
      />
      <div class="w-full max-w-full min-w-0 flex flex-col gap-1">
        <!-- 正在思考角标提示：用户面在产出正文前的等待反馈（"小钰正在思考"） -->
        <div
          v-if="props.loading && !hasRenderableAnswer"
          class="aicss-message-thinking self-start"
        >
          <ai-thinking-state :label="thinkingLabel" compact />
        </div>
        <!-- 任务进度：用户面唯一进度面（ZCode 风格内联折叠卡：任务清单 / 工具步骤 /
             子代理卡片）。不随 show_technical_details 隐藏——技术细节是给管理端的，
             进度是给用户的；技术细节开启时卡片展开区额外显示参数与原始结果。
             磁盘作业卡（清理/搬家/整理）的操作按钮把用户选择变成一条对话指令发回，
             与建议问题走同一条「点击 → 发送消息」链路。 -->
        <chat-progress-cards
          :thoughts="taskProgressThoughts"
          :conversation-id="props.conversation_id"
          :technical="props.show_technical_details"
          :drawer-width="props.progress_drawer_width"
          :stopped="props.stopped"
          :loading="props.loading"
          :latency="props.latency"
          :summary="answerSummary"
          @send="(text: string) => emits('selectSuggestedQuestion', text)"
        />
        <!-- AI消息（仅在无思考框且无答案时显示加载动画，避免与思考框重复） -->
        <div
          v-if="props.loading && !hasRenderableAnswer && !hasThoughtContent"
          class="chat-ai-message__loading"
        >
          <dot-flashing class="aicss-dot-flashing" />
        </div>
        <template v-else>
          <template v-for="part in renderedTextParts" :key="part.key">
            <MarkdownContent
              :content="part.text"
              class="chat-ai-message__body"
              :class="[props.message_class, isCurrentPlaying ? 'ai-message-playing' : '']"
            >
              <!-- 流式期仅显示光标：不传 :text——该组件会把 text 原样输出（裸 markdown），
                   与上方 markdown 渲染层叠加显示造成「格式全掉成裸 MD」的观感
                   （2026-10-07 实测）。内容展示统一由 MarkdownContent 负责。 -->
              <ai-streaming-text
                v-if="props.loading && props.answer"
                :streaming="true"
              />
            </MarkdownContent>
          </template>
          <button
            v-if="hasSensitiveContent && !revealedSensitive"
            type="button"
            class="chat-ai-message__reveal"
            @click="showPrivacyDialog = true"
          >
            {{ t('chat.messages.revealSensitive') }}
          </button>
          <chat-image-gallery
            v-if="galleryImages.length > 0"
            :images="galleryImages"
            :title="galleryTitle"
            class="message-gallery-card"
          />
          <chat-video-gallery
            v-if="galleryVideos.length > 0"
            :videos="galleryVideos"
            class="message-gallery-card"
          />
          <template v-for="part in renderedArtifactParts" :key="part.key">
            <div class="message-artifact-card">
              <div class="message-artifact-card__name">{{ part.name }}</div>
              <div class="message-artifact-card__meta">
                <span v-if="part.extension">{{ part.extension }}</span>
                <span v-if="typeof part.size === 'number'">{{ part.size }} bytes</span>
                <span v-else-if="part.mime_type">{{ part.mime_type }}</span>
              </div>
              <div class="message-artifact-card__actions">
                <button
                  v-if="safeArtifactHref(part.url)"
                  type="button"
                  class="message-artifact-card__link"
                  @click="openArtifactPreview(part)"
                >
                  {{ t('chat.deepTimeline.previewAttachment') }}
                </button>
                <button
                  v-if="safeArtifactHref(part.url)"
                  type="button"
                  class="message-artifact-card__link"
                  :disabled="downloadingKey === String(part.key || part.url || '')"
                  @click="downloadArtifactPart(part)"
                >
                  {{ t('chat.deepTimeline.downloadAttachment') }}
                </button>
              </div>
            </div>
          </template>
        </template>
        <!-- 消息展示与操作 -->
        <div class="flex items-center justify-between gap-3">
          <!-- 消息数据额外展示 -->
          <!-- 元信息：耗时从需求发出起实时走表（2026-10-14 产品要求——长任务/卡住时
               用户能看到 Agent 已工作多久，而不是完成后才知晓；每秒可见变化）。
               进行中走表与完成后的权威耗时共用同一「时分秒」格式（utils/duration.ts
               单一权威实现）：完成瞬间只换数值来源（墙钟读数 → 服务端 latency），
               不做格式换算切换。算力仅完成后有数据。 -->
          <a-space class="chat-ai-message__meta">
            <template #split>
              <a-divider direction="vertical" class="m-0" />
            </template>
            <div
              v-if="props.loading || safeLatency > 0"
              class="flex items-center gap-1 text-gray-500"
            >
              <icon-clock-circle v-if="props.loading" />
              <icon-check v-else />
              {{ formatDuration(props.loading ? liveElapsedSeconds : safeLatency, t) }}
              <!-- 明确「本轮」：latency 是本轮处理耗时（不含排队/等模型），任务坞显示的是
                   墙钟总时长；两者并存时需要让用户分清口径（I-026）。 -->
              <span v-if="!props.loading && safeLatency > 0" class="text-xs opacity-70">{{ t('chat.elapsedThisTurn') }}</span>
              <span v-if="props.stopped" class="text-xs text-orange-500">{{ t('chat.stopped') }}</span>
            </div>
            <!-- 旧「X Tokens」为旧系统遗留，2026-10-07 改为展示算力消耗（仅最新一轮有数据；
                 历史消息的消耗待服务端补充后展示） -->
            <div v-if="!props.loading && props.credits >= 0" class="text-gray-500">
              {{ t('billing.usage.messageTotal') }} {{ props.credits }} {{ t('billing.usage.unit') }}
            </div>
          </a-space>
          <!-- 播放音频&暂停播放 -->
          <div class="flex items-center gap-2">
            <!-- 重新生成：仅最新一条且非流式中开放（宿主通过 regenerable 控制） -->
            <icon-refresh
              v-if="props.regenerable"
              :class="actionIconClass"
              :title="t('chat.composer.regenerate')"
              @click="emits('regenerate')"
            />
            <icon-copy
              :class="actionIconClass"
              @click="handleCopyAnswer"
            />
            <template v-if="shouldRenderAudioAction">
              <template v-if="isCurrentLoading">
                <icon-loading class="text-brand-text" />
              </template>
              <template v-else-if="isCurrentPlaying">
                <icon-pause
                  class="text-brand-text cursor-pointer hover:text-brand-text"
                  @click="handleStopAudio"
                />
              </template>
              <template v-else-if="canShowAudioPlay">
                <icon-play-circle
                  :class="actionIconClass"
                  @click="handlePlayAudio"
                />
              </template>
            </template>
          </div>
        </div>
      </div>
      <!-- 任务完成后的评价卡片（1-5 星 + 可选文字）：只保留最新一条 -->
      <FeedbackRatingCard
        v-if="
          props.show_feedback &&
          !props.loading &&
          props.message_id &&
          props.conversation_id
        "
        :conversation-id="props.conversation_id"
        :message-id="props.message_id"
        :initial-score="Number(props.feedback?.score || 0) || null"
        :initial-comment="String(props.feedback?.comment || '')"
      />
      <!-- 建议问题列表 -->
      <PrivacyPinDialog
        v-model:visible="showPrivacyDialog"
        scope="secret_reveal"
        @unlocked="revealedSensitive = true"
      />
      <div v-if="props.suggested_questions.length > 0" class="max-w-full min-w-0 flex flex-col gap-2">
        <div v-for="(suggested_question, idx) in props.suggested_questions" :key="idx"
          class="glass-suggestion-bubble max-w-full px-4 py-2 border rounded-lg text-gray-700 cursor-pointer break-words transition-all duration-300"
          @click="() => emits('selectSuggestedQuestion', suggested_question)">
          {{ suggested_question }}
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.chat-ai-message__identity {
  display: flex;
  align-items: center;
  gap: 8px;
}

.chat-ai-message__name {
  color: var(--aicss-muted);
  font-size: 12px;
  font-weight: 600;
  line-height: 16px;
}

/* 助手正文：无气泡直出 markdown（对齐 ZCode），宽度撑满内容列 */
.chat-ai-message__body {
  width: 100%;
  min-width: 0;
  color: var(--aicss-text);
  font-size: 14px;
  line-height: 1.72;
  overflow-wrap: anywhere;
  word-break: break-word;
}

/* markdown-body 的默认 color/line-height 由全局 markdown.css 提供；
   对话正文需要沿用主题文字色与原有行高，避免深色皮肤下正文变暗。 */
.chat-ai-message__body :deep(.markdown-body) {
  color: var(--aicss-text);
  font-size: 14px;
  line-height: 1.72;
}

.chat-ai-message__reveal {
  align-self: flex-start;
  border: 0;
  background: transparent;
  color: var(--aicss-accent-text);
  font-size: 11px;
  cursor: pointer;
  padding: 0;
}

.chat-ai-message__body :deep(p),
.chat-ai-message__body :deep(ul),
.chat-ai-message__body :deep(ol),
.chat-ai-message__body :deep(pre),
.chat-ai-message__body :deep(blockquote) {
  max-width: 100%;
  overflow-wrap: anywhere;
}

.chat-ai-message__body :deep(pre) {
  overflow-x: auto;
}

.chat-ai-message__body :deep(code) {
  overflow-wrap: anywhere;
}

.chat-ai-message__loading {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
}

.chat-ai-message__meta {
  font-size: 12px;
  color: var(--aicss-muted);
}

.chat-ai-message__meta :deep(.arco-divider-vertical) {
  margin: 0;
  border-color: var(--aicss-border);
}

.aicss-message-thinking {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}

.aicss-message-reasoning-wrap {
  width: 100%;
  max-width: 100%;
}

.aicss-dot-flashing {
  --dot-color: var(--aicss-accent);
}


.message-artifact-card {
  width: min(420px, 100%);
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 14px 16px;
  border-radius: 18px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  box-shadow: var(--aicss-shadow-card);
}

.message-artifact-card__name {
  font-size: 14px;
  font-weight: 700;
  color: var(--aicss-text);
  word-break: break-all;
}

.message-artifact-card__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12px;
  color: var(--aicss-muted);
}

.message-artifact-card__actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

.message-artifact-card__link {
  font-size: 13px;
  color: var(--aicss-accent-text);
  text-decoration: none;
}

button.message-artifact-card__link {
  padding: 0;
  border: none;
  background: none;
  cursor: pointer;
  font-family: inherit;
}

.message-artifact-card__link:hover {
  text-decoration: underline;
}

.message-gallery-card {
  width: min(560px, 100%);
}

.glass-suggestion-bubble {
  background: var(--aicss-surface) !important;
  border: 1px solid var(--aicss-border-strong) !important;
  box-shadow: var(--aicss-shadow-card) !important;
  padding: 10px 14px !important;
  color: var(--aicss-text-2) !important;
  position: relative;
  overflow: hidden;
}

.glass-suggestion-bubble::before {
  content: none;
}

.glass-suggestion-bubble:hover {
  border-color: var(--aicss-border-strong) !important;
  background: var(--aicss-surface-2) !important;
  box-shadow: var(--aicss-shadow-elevated) !important;
}

:deep(.markdown-body p),
:deep(.markdown-body li),
:deep(.markdown-body blockquote) {
  overflow-wrap: anywhere;
}

.ai-message-playing {
  border-color: var(--aicss-accent) !important;
  animation: ai-message-breathing 1.2s ease-in-out infinite;
}

@keyframes ai-message-breathing {
  0%,
  100% {
    box-shadow:
      0 8px 32px var(--aicss-accent-soft),
      inset 0 1px 0 color-mix(in srgb, var(--aicss-surface) 88%, transparent),
      inset 0 -1px 0 color-mix(in srgb, var(--aicss-bg) 24%, transparent),
      0 0 0 0 var(--aicss-accent-soft);
    background: linear-gradient(
      135deg,
      color-mix(in srgb, var(--aicss-surface) 72%, transparent) 0%,
      color-mix(in srgb, var(--aicss-surface-2) 58%, transparent) 100%
    );
  }
  50% {
    box-shadow:
      0 12px 40px var(--aicss-accent-soft),
      inset 0 1px 0 color-mix(in srgb, var(--aicss-surface) 88%, transparent),
      inset 0 -1px 0 color-mix(in srgb, var(--aicss-bg) 28%, transparent),
      0 0 0 12px var(--aicss-accent-soft);
    background: linear-gradient(
      135deg,
      color-mix(in srgb, var(--aicss-surface) 88%, transparent) 0%,
      color-mix(in srgb, var(--aicss-surface-2) 72%, transparent) 100%
    );
  }
}

</style>
