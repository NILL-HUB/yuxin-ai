<script setup lang="ts">
/**
 * 任务清单卡（对话 UI 组件层）。
 *
 * 对齐 ZCode 的 todo 卡：把「任务拆解」渲染为可折叠的步骤清单，
 * 每步带状态点（待执行 / 进行中 / 已完成）。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import ChatCollapsibleCard from './ChatCollapsibleCard.vue'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'

const props = withDefaults(
  defineProps<{
    steps: Array<{ text?: string, status?: string }>
    status?: string
  }>(),
  { status: 'success' },
)

const { t } = useI18n()

const STATUS_KEYS: Record<string, string> = {
  pending: 'chat.progress.status.pending',
  running: 'chat.progress.status.running',
  success: 'chat.progress.status.success',
  error: 'chat.progress.status.error',
  // 用户停止时未执行的步骤：显式显示「已取消」，不再停在「待执行」
  cancelled: 'chat.progress.status.cancelled',
}

const normalizedSteps = computed(() =>
  (props.steps || [])
    .map((step) => ({
      text: String(step?.text || '').trim(),
      status: String(step?.status || 'pending'),
    }))
    .filter((step) => step.text !== ''),
)

const doneCount = computed(
  () => normalizedSteps.value.filter((step) => step.status === 'success').length,
)

const cardStatus = computed(() => {
  const raw = String(props.status || '')
  if (
    raw === 'running' ||
    raw === 'success' ||
    raw === 'error' ||
    raw === 'pending' ||
    raw === 'cancelled'
  ) {
    return raw as 'pending' | 'running' | 'success' | 'error' | 'cancelled'
  }
  return 'success' as const
})
</script>

<template>
  <ChatCollapsibleCard
    :title="t('chat.progress.planTitle')"
    :summary="t('chat.cards.todoSummary', { done: doneCount, total: normalizedSteps.length })"
    :status="cardStatus"
    :default-open="false"
    :collapsible="normalizedSteps.length > 0"
    data-test="chat-todo-card"
  >
    <template #icon>
      <icon-list />
    </template>
    <ul class="chat-todo-card__list">
      <li v-for="(step, index) in normalizedSteps" :key="index" class="chat-todo-card__item">
        <span class="chat-todo-card__dot" :class="`chat-todo-card__dot--${step.status}`" />
        <MarkdownContent class="chat-todo-card__text" variant="inline" :content="step.text" />
        <span class="chat-todo-card__state">
          {{ t(STATUS_KEYS[step.status] || STATUS_KEYS.pending) }}
        </span>
      </li>
    </ul>
  </ChatCollapsibleCard>
</template>

<style scoped>
.chat-todo-card__list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.chat-todo-card__item {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.chat-todo-card__dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--aicss-muted);
}

.chat-todo-card__dot--running {
  background: var(--aicss-accent);
  animation: chat-todo-pulse 1.4s ease infinite;
}

.chat-todo-card__dot--success {
  background: var(--aicss-success);
}

.chat-todo-card__dot--cancelled {
  background: var(--aicss-muted);
  opacity: 0.5;
}

.chat-todo-card__dot--error {
  background: var(--aicss-danger);
}

.chat-todo-card__text {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--aicss-text);
  overflow-wrap: anywhere;
}

.chat-todo-card__state {
  flex: none;
  color: var(--aicss-muted);
  font-size: 12px;
}

@keyframes chat-todo-pulse {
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
  .chat-todo-card__dot--running {
    animation: none;
  }
}
</style>
