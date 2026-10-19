<script setup lang="ts">
/**
 * 进度卡片装配器（对话 UI 组件层）。
 *
 * 把 `agent_progress` 事件流渲染为 ZCode 风格的内联折叠卡：
 * 任务清单（plan）→ 主智能体步骤（tool/subagent/memory）→ 子代理卡片（agent）。
 * 归组与合并逻辑在 `@/views/shared/chat-progress`（单一权威），本组件只负责渲染。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import ChatTodoCard from './ChatTodoCard.vue'
import ChatToolCallCard from './ChatToolCallCard.vue'
import ChatAgentCard from './ChatAgentCard.vue'
import ChatDiskToolCard from './ChatDiskToolCard.vue'
import {
  collectProgressEntries,
  groupProgressEntries,
} from '@/views/shared/chat-progress'

const props = withDefaults(
  defineProps<{
    thoughts: Array<Record<string, unknown>>
    /** 管理端调试面：工具卡展开显示参数/原始结果 */
    technical?: boolean
  }>(),
  { technical: false },
)

/** 磁盘卡按钮 → 一条对话指令（由上层转成用户消息发回给小钰）。 */
const emit = defineEmits<{ (e: 'send', text: string): void }>()

const { t } = useI18n()

const entries = computed(() => collectProgressEntries(props.thoughts))
const grouped = computed(() => groupProgressEntries(entries.value))

const memoryLines = computed(() =>
  grouped.value.memoryEntries.map((entry) => ({
    key: entry.key,
    status: String(entry.payload.status || 'running'),
    text:
      String(entry.payload.status || '') === 'running'
        ? t('chat.progress.memoryRunning')
        : t('chat.progress.memorySuccess'),
  })),
)

const hasContent = computed(
  () =>
    grouped.value.planEntries.length > 0 ||
    memoryLines.value.length > 0 ||
    grouped.value.mainStepEntries.length > 0 ||
    grouped.value.agentCards.length > 0,
)
</script>

<template>
  <div v-if="hasContent" class="chat-progress-cards" data-test="chat-progress-cards">
    <ChatTodoCard
      v-for="plan in grouped.planEntries"
      :key="plan.key"
      :steps="plan.payload.steps || []"
      :status="String(plan.payload.status || 'success')"
    />

    <div v-if="memoryLines.length > 0" class="chat-progress-cards__lines">
      <div v-for="line in memoryLines" :key="line.key" class="chat-progress-cards__line">
        <span class="chat-progress-cards__dot" :class="`chat-progress-cards__dot--${line.status}`" />
        <span>{{ line.text }}</span>
      </div>
    </div>

    <!-- 磁盘作业卡：工具声明 disk_card 时，用带现状数据与操作按钮的卡片替代通用工具卡
         （清理/搬家/整理三形态，见 ChatDiskToolCard）；按钮点击把用户选择变成一条对话指令发回。 -->
    <template v-for="entry in grouped.mainStepEntries" :key="entry.key">
      <ChatDiskToolCard
        v-if="entry.payload.disk_card"
        :payload="entry.payload"
        @send="(text: string) => emit('send', text)"
      />
      <ChatToolCallCard
        v-else
        :payload="entry.payload"
        :technical="props.technical"
      />
    </template>

    <ChatAgentCard
      v-for="card in grouped.agentCards"
      :key="card.id"
      :card="card"
      :technical="props.technical"
    />
  </div>
</template>

<style scoped>
.chat-progress-cards {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
}

.chat-progress-cards__lines {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.chat-progress-cards__line {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 0 2px;
  color: var(--aicss-muted);
  font-size: 12.5px;
}

.chat-progress-cards__dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--aicss-muted);
}

.chat-progress-cards__dot--running {
  background: var(--aicss-accent);
  animation: chat-progress-pulse 1.4s ease infinite;
}

.chat-progress-cards__dot--success {
  background: var(--aicss-success);
}

.chat-progress-cards__dot--error {
  background: var(--aicss-danger);
}

@keyframes chat-progress-pulse {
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
  .chat-progress-cards__dot--running {
    animation: none;
  }
}
</style>
