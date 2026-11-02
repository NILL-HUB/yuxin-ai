<script setup lang="ts">
/**
 * 折叠卡基座（对话 UI 组件层）。
 *
 * 对齐 ZCode 的对话呈现：思考/工具/子代理/任务清单都是「一行摘要 + chevron」的
 * 内联卡片，默认折叠，点击展开细节。视觉与动效集中在基座内部，业务卡只填内容——
 * 满足 AGENTS.md「统一的是抽象与封装」：业务卡（ChatToolCallCard 等）基于本基座组合，
 * 不在调用处裸写卡片样式。
 *
 * 颜色一律走主题 token（--aicss-*），随主题联动。
 */
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { formatDuration } from '@/shared/utils/duration'
import { useLiveElapsedSeconds } from '@/shared/hooks/use-live-elapsed-seconds'

type CardStatus = 'pending' | 'running' | 'success' | 'error' | 'cancelled'
type CardTone = 'neutral' | 'brand' | 'success' | 'danger'

const props = withDefaults(
  defineProps<{
    /** 标题（口语化中文） */
    title?: string
    /** 折叠时可见的一行摘要 */
    summary?: string
    status?: CardStatus
    /** 耗时（毫秒），>0 时在标题行右侧显示 */
    durationMs?: number
    /** 默认是否展开；运行中的最新卡片可传 true 展示实时内容 */
    defaultOpen?: boolean
    tone?: CardTone
    /** 紧凑模式：子代理卡内的明细行使用 */
    dense?: boolean
    /** 是否可折叠（无内容时退化为静态行） */
    collapsible?: boolean
  }>(),
  {
    title: '',
    summary: '',
    status: 'pending',
    durationMs: 0,
    defaultOpen: false,
    tone: 'neutral',
    dense: false,
    collapsible: true,
  },
)

const { t } = useI18n()

const isOpen = ref(props.defaultOpen)

// 运行中的最新卡片自动展开、结束后保持用户手动状态：仅当 defaultOpen 变化时同步
watch(
  () => props.defaultOpen,
  (value) => {
    isOpen.value = value
  },
)

const hasBody = computed(() => props.collapsible)

const toggle = () => {
  if (!hasBody.value) return
  isOpen.value = !isOpen.value
}

const statusDotClass = computed(() => `chat-card__dot--${props.status}`)

/** 运行中且后端未给耗时：实时走表（结束后冻结在最后读数，不换格式）。 */
const liveElapsedSeconds = useLiveElapsedSeconds(
  () => props.status === 'running' && Number(props.durationMs) <= 0,
)

// 耗时统一走 utils/duration.ts 的权威实现（禁止在此自写 `2.5s` / `1325ms`
// 这类需要用户心算的格式；亚秒级由权威实现收束为 `0.03秒` 式读数）。
const durationLabel = computed(() => {
  const ms = Number(props.durationMs)
  // 亚 100ms 的读数对用户没有信息量（会显示成 0.00秒），直接不展示
  if (Number.isFinite(ms) && ms >= 100) {
    return formatDuration(ms / 1000, t)
  }
  if (props.status === 'running' || liveElapsedSeconds.value > 0) {
    return formatDuration(liveElapsedSeconds.value, t)
  }
  return ''
})
</script>

<template>
  <div
    class="chat-card"
    :class="[`chat-card--${props.tone}`, { 'chat-card--dense': props.dense }]"
    data-test="chat-collapsible-card"
  >
    <button
      type="button"
      class="chat-card__head"
      :disabled="!hasBody"
      :aria-expanded="isOpen"
      @click="toggle"
    >
      <span class="chat-card__dot" :class="statusDotClass" aria-hidden="true" />
      <span v-if="$slots.icon" class="chat-card__icon">
        <slot name="icon" />
      </span>
      <span class="chat-card__title">
        <slot name="title">{{ props.title }}</slot>
      </span>
      <span v-if="props.summary" class="chat-card__summary">{{ props.summary }}</span>
      <span v-if="durationLabel" class="chat-card__duration">{{ durationLabel }}</span>
      <span v-if="$slots.extra" class="chat-card__extra" @click.stop>
        <slot name="extra" />
      </span>
      <icon-down
        v-if="hasBody"
        class="chat-card__chevron"
        :class="{ 'chat-card__chevron--open': isOpen }"
        :title="isOpen ? t('chat.cards.collapse') : t('chat.cards.expand')"
      />
    </button>
    <div v-if="hasBody && isOpen" class="chat-card__body">
      <slot />
    </div>
  </div>
</template>

<style scoped>
.chat-card {
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface);
  overflow: hidden;
}

.chat-card--dense {
  border: none;
  background: transparent;
  border-radius: 0;
}

.chat-card__head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 7px 10px;
  border: none;
  background: transparent;
  color: var(--aicss-text);
  font-size: 13px;
  line-height: 18px;
  text-align: left;
  cursor: pointer;
}

.chat-card--dense .chat-card__head {
  padding: 3px 0;
  font-size: 12.5px;
  cursor: default;
}

.chat-card__head:disabled {
  cursor: default;
}

.chat-card__head:hover:not(:disabled) {
  background: var(--aicss-surface-2);
}

.chat-card__dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--aicss-muted);
}

.chat-card__dot--running {
  background: var(--aicss-accent);
  animation: chat-card-pulse 1.4s ease infinite;
}

.chat-card__dot--success {
  background: var(--aicss-success);
}

.chat-card__dot--error {
  background: var(--aicss-danger);
}

.chat-card__dot--cancelled {
  background: var(--aicss-muted);
}

.chat-card__icon {
  display: inline-flex;
  flex: none;
  color: var(--aicss-muted);
}

.chat-card__title {
  flex: none;
  font-weight: 500;
  color: var(--aicss-text);
  white-space: nowrap;
}

.chat-card__summary {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--aicss-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-card__duration,
.chat-card__extra {
  flex: none;
  font-size: 12px;
  color: var(--aicss-muted);
}

.chat-card__chevron {
  flex: none;
  font-size: 12px;
  color: var(--aicss-muted);
  transition: transform 0.16s ease;
}

.chat-card__chevron--open {
  transform: rotate(180deg);
}

.chat-card__body {
  padding: 8px 10px 10px;
  border-top: 1px solid var(--aicss-border);
  font-size: 12.5px;
  color: var(--aicss-text-2, var(--aicss-text));
  overflow-wrap: anywhere;
}

.chat-card--dense .chat-card__body {
  padding: 2px 0 4px 15px;
  border-top: none;
}

@keyframes chat-card-pulse {
  0%,
  100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.4;
    transform: scale(0.8);
  }
}

@media (prefers-reduced-motion: reduce) {
  .chat-card__dot--running {
    animation: none;
  }
  .chat-card__chevron {
    transition: none;
  }
}
</style>
