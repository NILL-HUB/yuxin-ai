<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch, type PropType } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { formatDuration } from '@/shared/utils/duration'
import { useLiveElapsedSeconds } from '@/shared/hooks/use-live-elapsed-seconds'
import DotFlashing from '@/shared/components/DotFlashing.vue'
import { useAudioPlayer } from '@/shared/hooks/use-audio'
import { useMarkdownRenderer } from '@/shared/hooks/use-markdown-renderer'
import { copyTextToClipboard } from '@/shared/utils/clipboard'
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
import AppButton from '@/shared/components/AppButton.vue'
import { openWorkbench } from '@/shared/views/workbench'
import { submitMessageFeedback } from '@/shared/services/conversation'

/** 产物卡片「预览」：打开右侧工作台「文件」作业面（统一预览组件，按扩展名分派） */
const openArtifactPreview = (part: { name?: string; url?: string; extension?: string }) => {
  const url = String(part.url || '').trim()
  if (!url) return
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
import 'github-markdown-css/github-markdown-light.css'
import 'highlight.js/styles/github.css'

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
})
const emits = defineEmits(['selectSuggestedQuestion'])
const { t } = useI18n()
const { renderMarkdown, handleMarkdownCopyClick } = useMarkdownRenderer()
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
const renderedTextParts = ref<Array<{ key: string, html: string }>>([])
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
        html: renderMarkdown(text),
      }
    })
}

// 渲染节流：用 requestAnimationFrame 合并多次 SSE 事件为单帧渲染
// 真流式模式下每个 LLM token 都会触发 resolvedAnswerParts 变化，
// 不节流会导致每个 token 都全量重算 markdown（含语法高亮），造成严重闪烁
watch(
  () => [resolvedAnswerParts.value, revealedSensitive.value, privacyEnabled.value],
  () => {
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
  await copyTextToClipboard(props.answer)
  Message.success(t('chat.messages.aiCopied'))
}

// ── 消息反馈（点赞/点踩）────────────────────────────────────────
// 点踩即刻上报（低摩擦），原因 chips 可选补充；不直接改 Agent 配置，
// 只把该条 episode 优先标为 unresolved 并进入离线归因。
const feedbackRating = ref<'positive' | 'negative' | ''>('')
const feedbackReason = ref('')
const feedbackSubmitting = ref(false)
const showFeedbackReasons = ref(false)
const feedbackReasons = ['incorrect', 'incomplete', 'misunderstood', 'slow', 'other'] as const
const canFeedback = computed(
  () => Boolean(!props.loading && props.message_id && props.conversation_id),
)

const submitFeedback = async (rating: 'positive' | 'negative', reason = '') => {
  if (!canFeedback.value || feedbackSubmitting.value) return
  feedbackSubmitting.value = true
  try {
    await submitMessageFeedback(props.conversation_id, props.message_id, rating, reason)
    feedbackRating.value = rating
    feedbackReason.value = reason
    if (rating === 'positive') {
      showFeedbackReasons.value = false
      Message.success(t('chat.messages.feedbackThanks'))
    } else {
      showFeedbackReasons.value = true
    }
  } catch {
    Message.error(t('chat.messages.feedbackFailed'))
  } finally {
    feedbackSubmitting.value = false
  }
}

const selectFeedbackReason = async (reason: string) => {
  feedbackReason.value = reason
  // 注意：submitFeedback 的 negative 分支会重新展开原因面板（点击踩的首次流程），
  // 这里必须在提交完成后再收起，否则选完原因面板又弹回来。
  await submitFeedback('negative', reason)
  showFeedbackReasons.value = false
  Message.success(t('chat.messages.feedbackThanks'))
}

const handleMarkdownClick = async (event: MouseEvent) => {
  await handleMarkdownCopyClick(event, { successMessage: t('chat.messages.codeCopied') })
}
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
          <ai-thinking-state :label="t('chat.progress.thinking')" compact />
        </div>
        <!-- 任务进度：用户面唯一进度面（ZCode 风格内联折叠卡：任务清单 / 工具步骤 /
             子代理卡片）。不随 show_technical_details 隐藏——技术细节是给管理端的，
             进度是给用户的；技术细节开启时卡片展开区额外显示参数与原始结果。
             磁盘作业卡（清理/搬家/整理）的操作按钮把用户选择变成一条对话指令发回，
             与建议问题走同一条「点击 → 发送消息」链路。 -->
        <chat-progress-cards
          :thoughts="taskProgressThoughts"
          :technical="props.show_technical_details"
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
            <div
              :class="[
                'chat-ai-message__body markdown-body',
                props.message_class,
                isCurrentPlaying ? 'ai-message-playing' : '',
              ]"
              @click="handleMarkdownClick"
            >
              <div class="chat-ai-message__body-inner" v-html="part.html"></div>
              <!-- 流式期仅显示光标：不传 :text——该组件会把 text 原样输出（裸 markdown），
                   与上方 v-html 渲染层叠加显示造成「格式全掉成裸 MD」的观感
                   （2026-10-07 实测）。内容展示统一由 renderedTextParts 的 markdown 层负责。 -->
              <ai-streaming-text
                v-if="props.loading && props.answer"
                :streaming="true"
              />
            </div>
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
            :title="t('chat.gallery.generatedImages')"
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
                  v-if="part.url"
                  type="button"
                  class="message-artifact-card__link"
                  @click="openArtifactPreview(part)"
                >
                  {{ t('chat.deepTimeline.previewAttachment') }}
                </button>
                <a
                  class="message-artifact-card__link"
                  :href="part.url"
                  target="_blank"
                  rel="noreferrer"
                >
                  {{ t('chat.deepTimeline.downloadAttachment') }}
                </a>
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
            <div class="flex items-center gap-1 text-gray-500">
              <icon-clock-circle v-if="props.loading" />
              <icon-check v-else />
              {{ formatDuration(props.loading ? liveElapsedSeconds : safeLatency, t) }}
            </div>
            <!-- 旧「X Tokens」为旧系统遗留，2026-10-07 改为展示算力消耗（仅最新一轮有数据；
                 历史消息的消耗待服务端补充后展示） -->
            <div v-if="!props.loading && props.credits >= 0" class="text-gray-500">
              {{ t('billing.usage.messageTotal') }} {{ props.credits }} {{ t('billing.usage.unit') }}
            </div>
          </a-space>
          <!-- 播放音频&暂停播放 -->
          <div class="flex items-center gap-2">
            <icon-copy
              :class="actionIconClass"
              @click="handleCopyAnswer"
            />
            <!-- 反馈入口必须常驻可见：历史实现沿用复制按钮的 actionIconClass
                 （opacity-0 + pointer-events-none，仅 hover 可见），用户根本发现不了，
                 也无法用键盘/触屏触达。 -->
            <AppButton
              v-if="canFeedback"
              variant="text"
              size="mini"
              icon-only
              :status="feedbackRating === 'positive' ? 'success' : 'normal'"
              :title="t('chat.messages.feedbackHelpful')"
              :aria-label="t('chat.messages.feedbackHelpful')"
              @click="submitFeedback('positive')"
            >
              <icon-thumb-up />
            </AppButton>
            <AppButton
              v-if="canFeedback"
              variant="text"
              size="mini"
              icon-only
              :status="feedbackRating === 'negative' ? 'danger' : 'normal'"
              :title="t('chat.messages.feedbackNotHelpful')"
              :aria-label="t('chat.messages.feedbackNotHelpful')"
              @click="submitFeedback('negative')"
            >
              <icon-thumb-down />
            </AppButton>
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
        <div
          v-if="showFeedbackReasons"
          class="mt-2 flex flex-wrap items-center gap-2 text-xs text-gray-500"
        >
          <span>{{ t('chat.messages.feedbackReasonPrompt') }}</span>
          <a-tag
            v-for="reason in feedbackReasons"
            :key="reason"
            checkable
            :checked="feedbackReason === reason"
            @check="selectFeedbackReason(reason)"
          >
            {{ t(`chat.messages.feedbackReasons.${reason}`) }}
          </a-tag>
        </div>
      </div>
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

.chat-ai-message__reveal {
  align-self: flex-start;
  border: 0;
  background: transparent;
  color: var(--aicss-accent-text);
  font-size: 11px;
  cursor: pointer;
  padding: 0;
}

.chat-ai-message__body-inner {
  min-width: 0;  overflow-wrap: anywhere;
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

:deep(.markdown-body) {
  background: transparent;
}

:deep(.markdown-body p),
:deep(.markdown-body li),
:deep(.markdown-body blockquote) {
  overflow-wrap: anywhere;
}

:deep(.markdown-body .md-code-block) {
  max-width: 100%;
  min-width: 0;
  margin: 0 0 12px 0;
  border: 1px solid var(--aicss-border);
  border-radius: 10px;
  overflow-x: auto;
}

:deep(.markdown-body .md-code-header) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
  padding: 6px 10px;
  background: var(--aicss-surface-2);
  border-bottom: 1px solid var(--aicss-border);
}

:deep(.markdown-body .md-code-lang) {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aicss-muted);
  font-size: 12px;
  line-height: 16px;
}

:deep(.markdown-body .md-code-copy-btn) {
  flex-shrink: 0;
  border: none;
  background: transparent;
  color: var(--aicss-text-2);
  font-size: 12px;
  line-height: 16px;
  cursor: pointer;
}

:deep(.markdown-body .md-code-copy-btn:hover) {
  color: var(--aicss-text);
}

:deep(.markdown-body .md-code-copy-btn:disabled) {
  color: var(--aicss-subtle);
  cursor: default;
}

:deep(.markdown-body pre.hljs) {
  max-width: 100%;
  margin: 0;
  border: 0;
  border-radius: 0;
  overflow-x: auto;
}

:deep(.markdown-body table) {
  max-width: 100%;
  overflow-x: auto;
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
