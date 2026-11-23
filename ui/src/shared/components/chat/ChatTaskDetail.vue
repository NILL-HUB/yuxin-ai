<script setup lang="ts">
/**
 * 任务详情正文（只读回看）。
 *
 * 为什么单独抽组件：任务详情此前用 `<p white-space: pre-wrap>` 直接输出纯文本，
 * Markdown 表格/标题/加粗全部显示成原始符号（2026-11-24 组件截图）。抽出来后
 * 统一走 `MarkdownContent`，也便于单测覆盖「表格正确渲染」这条回归。
 *
 * 数据来源：`GET /conversations/<id>/tasks/<task_session_id>`
 * - `task`   任务元信息（agent/status/summary）
 * - `result` 完整结果全文（列表接口只有 500 字预览）
 * - `messages` 子会话消息（detached 任务才有）
 * - `trace`  父消息执行轨迹（inline 任务）
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'

const props = defineProps<{
  detail: Record<string, unknown> | null
  loading?: boolean
  error?: string
}>()

const { t } = useI18n()

const taskMeta = computed(
  () => (props.detail?.task as Record<string, unknown>) || {},
)
const taskResult = computed(() => String(props.detail?.result || '').trim())
const taskMessages = computed(
  () => (props.detail?.messages as Array<Record<string, unknown>>) || [],
)
const taskTrace = computed(() =>
  ((props.detail?.trace as Array<Record<string, unknown>>) || [])
    .filter((row) => row.thought || row.observation)
    .slice(-100),
)
const hasContent = computed(
  () =>
    !!taskResult.value || taskMessages.value.length > 0 || taskTrace.value.length > 0,
)
</script>

<template>
  <div v-if="loading" class="chat-task-detail__hint">
    {{ t('chat.progress.tasks.loading') }}
  </div>
  <AppEmpty v-else-if="error" variant="inline" :title="error" />
  <div v-else-if="detail" class="chat-task-detail">
    <div class="chat-task-detail__meta">
      <strong>{{ taskMeta.agent_name || taskMeta.task_id }}</strong>
      <span>{{ taskMeta.status }} · {{ taskMeta.summary }}</span>
    </div>
    <section v-if="taskResult">
      <h4>{{ t('chat.progress.tasks.result') }}</h4>
      <div class="chat-task-detail__result" data-test="chat-task-result">
        <MarkdownContent :content="taskResult" variant="compact" />
      </div>
    </section>
    <section v-if="taskMessages.length">
      <h4>{{ t('chat.progress.tasks.messages') }}</h4>
      <article
        v-for="item in taskMessages"
        :key="String(item.id)"
        class="chat-task-detail__message"
        data-test="chat-task-message"
      >
        <p v-if="item.query" class="chat-task-detail__query">{{ item.query }}</p>
        <MarkdownContent
          v-if="item.answer"
          :content="String(item.answer)"
          variant="compact"
        />
      </article>
    </section>
    <section v-if="taskTrace.length">
      <h4>{{ t('chat.progress.tasks.trace') }}</h4>
      <div
        v-for="(row, index) in taskTrace"
        :key="index"
        class="chat-task-detail__trace"
        data-test="chat-task-trace"
      >
        <MarkdownContent
          :content="String(row.thought || row.observation || '')"
          variant="compact"
        />
      </div>
    </section>
    <AppEmpty
      v-if="!hasContent"
      variant="inline"
      :title="t('chat.progress.tasks.noDetail')"
    />
  </div>
</template>

<style scoped>
.chat-task-detail {
  display: flex;
  flex-direction: column;
  gap: 14px;
  font-size: 13px;
  line-height: 1.65;
}

.chat-task-detail__hint {
  color: var(--aicss-muted);
}

.chat-task-detail__meta {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--aicss-border);
}

.chat-task-detail__message,
.chat-task-detail__trace,
.chat-task-detail__result {
  margin: 6px 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  word-break: break-word;
  overflow-wrap: anywhere;
}

.chat-task-detail__query {
  margin: 0 0 6px;
  color: var(--aicss-muted);
  white-space: pre-wrap;
}
</style>
