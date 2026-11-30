<script setup lang="ts">
/**
 * 排队消息条（所有对话入口共用）。
 *
 * 展示当前会话的排队消息（服务端 Redis，多端一致）：可删除任意一条、
 * 暂停态可一键继续。样式只走主题 token，不硬编码颜色。
 */
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import type { ChatQueueItem } from '@/shared/services/chat-queue'

withDefaults(
  defineProps<{
    items: ChatQueueItem[]
    paused?: boolean
    claiming?: boolean
    /** 会话有执行中的 run（服务端派发/外部 run） */
    active?: boolean
    /** 正在被执行的那条排队消息的文本（跨端共享；空表示无可展示项） */
    activeQuery?: string
  }>(),
  { paused: false, claiming: false, active: false, activeQuery: '' },
)

const emit = defineEmits<{
  (e: 'remove', itemId: string): void
  (e: 'resume'): void
}>()

const { t } = useI18n()
</script>

<template>
  <div class="chat-queue" data-test="chat-queue-bar">
    <div class="chat-queue__header">
      <span class="chat-queue__icon" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9">
          <path
            stroke-linecap="round"
            stroke-linejoin="round"
            d="M4 7h16M4 12h10M4 17h7"
          />
        </svg>
      </span>
      <span class="chat-queue__title">
        {{
          items.length > 0
            ? t('chat.queue.title', { count: items.length })
            : t('chat.queue.titleGeneric')
        }}
      </span>
      <span v-if="paused" class="chat-queue__badge">{{ t('chat.queue.paused') }}</span>
      <span v-else-if="active" class="chat-queue__badge chat-queue__badge--active">
        {{ t('chat.queue.running') }}
      </span>
      <span v-else-if="claiming" class="chat-queue__badge chat-queue__badge--active">
        {{ t('chat.queue.claiming') }}
      </span>
      <span class="chat-queue__spacer" />
      <AppButton
        v-if="paused"
        variant="primary"
        size="small"
        data-test="chat-queue-resume"
        @click="emit('resume')"
      >
        {{ t('chat.queue.resume') }}
      </AppButton>
    </div>

    <!-- 正在执行的那条：出队后由 run 承接，让其他端看到「第 1 条已消费」 -->
    <div
      v-if="active && activeQuery"
      class="chat-queue__item chat-queue__item--running"
      data-test="chat-queue-active-item"
    >
      <span class="chat-queue__index chat-queue__index--running">
        <span class="chat-queue__dot" aria-hidden="true" />
      </span>
      <span class="chat-queue__text" :title="activeQuery">{{ activeQuery }}</span>
      <span class="chat-queue__running-label">{{ t('chat.queue.runningNow') }}</span>
    </div>

    <ul class="chat-queue__list">
      <li v-for="(item, index) in items" :key="item.id" class="chat-queue__item">
        <span class="chat-queue__index">{{ index + 1 }}</span>
        <span class="chat-queue__text" :title="item.query">{{ item.query }}</span>
        <AppButton
          variant="text"
          status="danger"
          size="mini"
          icon-only
          :title="t('chat.queue.remove')"
          :aria-label="t('chat.queue.remove')"
          @click="emit('remove', item.id)"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12" />
          </svg>
        </AppButton>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.chat-queue {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border: 1px dashed var(--aicss-border-strong);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-bg-subtle);
}

.chat-queue__item--running {
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-accent-soft);
}

.chat-queue__index--running {
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.chat-queue__dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--aicss-accent);
  animation: chat-queue-pulse 1.4s ease-in-out infinite;
}

@keyframes chat-queue-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.35;
  }
}

.chat-queue__running-label {
  flex: 0 0 auto;
  font-size: 11px;
  color: var(--aicss-accent);
}

.chat-queue__header {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.chat-queue__icon {
  display: inline-flex;
  width: 14px;
  height: 14px;
  color: var(--aicss-muted);
  flex: none;
}

.chat-queue__icon svg {
  width: 100%;
  height: 100%;
}

.chat-queue__title {
  font-size: 12px;
  color: var(--aicss-muted);
  white-space: nowrap;
}

.chat-queue__badge {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  color: var(--aicss-warning);
  background: var(--aicss-warning-soft);
  white-space: nowrap;
}

.chat-queue__badge--active {
  color: var(--aicss-accent-text);
  background: var(--aicss-accent-soft);
}

.chat-queue__spacer {
  flex: 1;
}

.chat-queue__list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 132px;
  overflow-y: auto;
  margin: 0;
  padding: 0;
  list-style: none;
}

.chat-queue__list::-webkit-scrollbar {
  width: 6px;
}

.chat-queue__list::-webkit-scrollbar-thumb {
  border-radius: 999px;
  background: var(--aicss-border-strong);
}

.chat-queue__item {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding: 2px 4px;
  border-radius: var(--aicss-radius-sm);
}

.chat-queue__item :deep(svg) {
  width: 12px;
  height: 12px;
  flex: none;
}

.chat-queue__item:hover {
  background: var(--aicss-surface);
}

.chat-queue__index {
  flex: none;
  width: 16px;
  font-size: 11px;
  color: var(--aicss-muted);
  text-align: right;
}

.chat-queue__text {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  color: var(--aicss-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
