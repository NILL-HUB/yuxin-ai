<script setup lang="ts">
/**
 * 运行活动胶囊（ZCode 风格完成卡，2026-11-28）。
 *
 * 一轮任务结束后在对话流顶部留一行「✓ 已完成 · 用时 1分23秒 · 8 步 · 摘要」，
 * 点击展开/收起工作细节（思考行、工具卡、子代理卡），让用户不必在刷屏的
 * 过程卡里找最终报告。进行中显示「执行中」并保持细节展开。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { RunActivity } from '@/shared/views/chat-progress'
import { formatRunDuration } from '@/shared/views/chat-progress'

const props = defineProps<{
  activity: RunActivity
  expanded: boolean
}>()

const emit = defineEmits<{ (event: 'toggle'): void }>()

const { t } = useI18n()

const statusLabel = computed(() => {
  const key = `chat.activity.status.${props.activity.status}`
  const label = t(key)
  return label === key ? t('chat.activity.status.completed') : label
})

const durationText = computed(() =>
  props.activity.durationSeconds > 0
    ? formatRunDuration(props.activity.durationSeconds, t)
    : '',
)

const stepText = computed(() => {
  if (!props.activity.stepCount) return ''
  return t('chat.activity.steps', {
    steps: props.activity.stepCount,
    tools: props.activity.toolCount,
  })
})
</script>

<template>
  <button
    type="button"
    class="chat-activity"
    :class="`is-${activity.status}`"
    data-test="chat-activity"
    :aria-expanded="expanded"
    :title="activity.summary"
    @click="emit('toggle')"
  >
    <span class="chat-activity__dot" aria-hidden="true" />
    <span class="chat-activity__status">{{ statusLabel }}</span>
    <span v-if="durationText" class="chat-activity__meta">
      {{ t('chat.activity.duration', { duration: durationText }) }}
    </span>
    <span v-if="stepText" class="chat-activity__meta">{{ stepText }}</span>
    <span v-if="activity.summary" class="chat-activity__summary">{{ activity.summary }}</span>
    <span class="chat-activity__hint">
      {{ expanded ? t('chat.activity.hideDetails') : t('chat.activity.showDetails') }}
    </span>
    <svg
      class="chat-activity__chevron"
      :class="{ 'is-open': expanded }"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="2"
      stroke-linecap="round"
      stroke-linejoin="round"
      aria-hidden="true"
    >
      <path d="M6 9l6 6 6-6" />
    </svg>
  </button>
</template>

<style scoped>
.chat-activity {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 6px 10px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
  color: var(--aicss-text-2);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.chat-activity:hover {
  border-color: var(--aicss-border-strong);
}
.chat-activity__dot {
  flex: 0 0 auto;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--aicss-success);
}
.chat-activity.is-failed .chat-activity__dot {
  background: var(--aicss-danger);
}
.chat-activity.is-stopped .chat-activity__dot {
  background: var(--aicss-warning);
}
.chat-activity.is-running .chat-activity__dot {
  background: var(--aicss-accent);
  animation: chat-activity-pulse 1.2s ease-in-out infinite;
}
.chat-activity__status {
  flex: 0 0 auto;
  font-weight: 700;
  color: var(--aicss-text);
}
.chat-activity.is-failed .chat-activity__status {
  color: var(--aicss-danger);
}
.chat-activity.is-stopped .chat-activity__status {
  color: var(--aicss-warning);
}
.chat-activity__meta {
  flex: 0 0 auto;
  color: var(--aicss-muted);
}
.chat-activity__summary {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aicss-muted);
}
.chat-activity__hint {
  flex: 0 0 auto;
  font-size: 11px;
  color: var(--aicss-muted);
}
.chat-activity__chevron {
  flex: 0 0 auto;
  width: 12px;
  height: 12px;
  transition: transform 0.16s ease;
}
.chat-activity__chevron.is-open {
  transform: rotate(180deg);
}
@media (max-width: 640px) {
  .chat-activity__hint,
  .chat-activity__summary {
    display: none;
  }
}
@keyframes chat-activity-pulse {
  0%,
  100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.45;
    transform: scale(0.82);
  }
}
</style>
