<script setup lang="ts">
/**
 * 终端 / 沙箱执行卡（对话 UI 组件层）。
 *
 * 用户面不只显示「用了本机终端」：命令、工作目录、Shell、退出码与**有界输出预览**
 * 都直接可见（后端 `user_progress.build_tool_*_display_payload` 统一构造，
 * 敏感片段已打码、输出只取末尾 20 行）。完整输出仍由工具结果原文承载，
 * 这里只负责把「跑到哪了、跑成什么样」讲清楚。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import ChatCollapsibleCard from './ChatCollapsibleCard.vue'
import AppButton from '@/shared/components/AppButton.vue'
import type { TaskProgressPayload } from '@/shared/views/chat-stream'

const props = withDefaults(
  defineProps<{
    payload: TaskProgressPayload
    /** 管理端调试面：额外展示 detail（长文本说明） */
    technical?: boolean
    /** 是否允许在卡内停止后台任务（子代理卡内不提供，避免无 send 通道时按钮失效） */
    showStop?: boolean
    /** 连续同类步骤的重复次数（>1 时标题显示 ×N） */
    repeat?: number
  }>(),
  { technical: false, showStop: false, repeat: 1 },
)

const emit = defineEmits<{ (e: 'send', text: string): void }>()

const { t } = useI18n()

const isBackground = computed(() => Boolean(props.payload.background))

const kind = computed(() =>
  String(props.payload.tool_kind || '') === 'sandbox' ? 'sandbox' : 'terminal',
)

const status = computed(() => {
  const raw = String(props.payload.status || '')
  if (raw === 'running' || raw === 'success' || raw === 'error' || raw === 'pending') {
    return raw as 'pending' | 'running' | 'success' | 'error'
  }
  return 'pending' as const
})

const TITLE_KEYS: Record<string, string> = {
  'terminal:running': 'chat.progress.terminal.running',
  'terminal:success': 'chat.progress.terminal.success',
  'terminal:error': 'chat.progress.terminal.error',
  'sandbox:running': 'chat.progress.terminal.sandboxRunning',
  'sandbox:success': 'chat.progress.terminal.sandboxSuccess',
  'sandbox:error': 'chat.progress.terminal.sandboxError',
  'background:running': 'chat.progress.terminal.backgroundRunning',
  'background:success': 'chat.progress.terminal.backgroundSuccess',
  'background:error': 'chat.progress.terminal.backgroundError',
}

const title = computed(() => {
  const prefix = isBackground.value ? 'background' : kind.value
  const base = t(TITLE_KEYS[`${prefix}:${status.value}`] || TITLE_KEYS['terminal:running'])
  const repeat = Number(props.repeat || 1)
  return repeat > 1 ? `${base} ×${repeat}` : base
})

const canStop = computed(
  () =>
    props.showStop &&
    isBackground.value &&
    status.value === 'running' &&
    Boolean(props.payload.task_id),
)

const stopTask = () => {
  if (!canStop.value) return
  emit(
    'send',
    t('chat.progress.terminal.stopCommand', { taskId: String(props.payload.task_id || '') }),
  )
}

const canContinue = computed(
  () =>
    props.showStop &&
    isBackground.value &&
    Boolean(props.payload.task_id) &&
    (status.value === 'success' || status.value === 'error'),
)

const continueTask = () => {
  if (!canContinue.value) return
  emit(
    'send',
    t('chat.progress.terminal.continueCommand', {
      taskId: String(props.payload.task_id || ''),
    }),
  )
}

const firstLine = (value: unknown) => String(value || '').split('\n')[0].trim()

/** 折叠态摘要：优先用后端给的结果摘要，否则退化为命令行首行。 */
const summary = computed(() => String(props.payload.summary || '') || firstLine(props.payload.command))

const hasBody = computed(
  () =>
    Boolean(props.payload.command) ||
    Boolean(props.payload.output_preview) ||
    Boolean(props.payload.cwd) ||
    props.payload.exit_code !== undefined,
)

const exitLabel = computed(() =>
  props.payload.exit_code === undefined
    ? ''
    : t('chat.progress.terminal.exitCode', { code: props.payload.exit_code }),
)

const exitFailed = computed(() => Number(props.payload.exit_code) !== 0)

const batchLabel = computed(() => {
  const total = Number(props.payload.parallel_total || 0)
  if (total <= 1) return ''
  return t('chat.progress.batchIndex', {
    index: Number(props.payload.parallel_index || 1),
    total,
  })
})
</script>

<template>
  <ChatCollapsibleCard
    :title="title"
    :summary="summary"
    :status="status"
    :duration-ms="Number(payload.duration_ms || 0)"
    :collapsible="hasBody"
    :default-open="status === 'running' && hasBody"
    data-test="chat-terminal-card"
  >
    <template #icon>
      <icon-code />
    </template>
    <template #extra>
      <span v-if="isBackground" class="chat-terminal__badge" data-test="chat-terminal-background">
        {{ t('chat.progress.terminal.backgroundBadge') }}
      </span>
      <span
        v-if="payload.over_budget && status === 'running'"
        class="chat-terminal__badge chat-terminal__badge--warn"
        data-test="chat-terminal-over-budget"
      >
        {{ t('chat.progress.terminal.overBudget') }}
      </span>
      <span v-if="batchLabel" class="chat-terminal__batch">{{ batchLabel }}</span>
    </template>
    <div
      v-if="payload.cwd || payload.shell || exitLabel"
      class="chat-terminal__meta"
    >
      <span v-if="payload.cwd" class="chat-terminal__meta-item">
        {{ t('chat.progress.terminal.cwd') }}：{{ payload.cwd }}
      </span>
      <span v-if="payload.shell" class="chat-terminal__meta-item">
        {{ t('chat.progress.terminal.shell') }}：{{ payload.shell }}
      </span>
      <span
        v-if="exitLabel"
        class="chat-terminal__meta-item"
        :class="{ 'chat-terminal__meta-item--error': exitFailed }"
      >
        {{ exitLabel }}
      </span>
    </div>
    <div v-if="canStop || canContinue" class="chat-terminal__actions">
      <AppButton
        v-if="canStop"
        variant="danger"
        size="mini"
        data-test="chat-terminal-stop"
        @click="stopTask"
      >
        {{ t('chat.progress.terminal.stop') }}
      </AppButton>
      <AppButton
        v-else
        variant="primary"
        size="mini"
        data-test="chat-terminal-continue"
        @click="continueTask"
      >
        {{ t('chat.progress.terminal.continue') }}
      </AppButton>
      <span class="chat-terminal__note">
        {{ t('chat.progress.terminal.taskId') }}：{{ payload.task_id }}
      </span>
    </div>
    <pre v-if="payload.command" class="chat-terminal__command">{{ payload.command }}</pre>
    <template v-if="payload.output_preview">
      <div class="chat-terminal__output-head">
        <span>{{ t('chat.progress.terminal.output') }}</span>
        <span
          v-if="payload.partial || status === 'running'"
          class="chat-terminal__live"
          data-test="chat-terminal-live"
        >
          {{ t('chat.progress.terminal.live') }}
        </span>
      </div>
      <pre class="chat-terminal__output" data-test="chat-terminal-output">{{ payload.output_preview }}</pre>
      <div v-if="payload.output_truncated" class="chat-terminal__note">
        {{ t('chat.progress.terminal.outputTruncated') }}
      </div>
    </template>
    <p v-if="technical && payload.detail" class="chat-terminal__note">{{ payload.detail }}</p>
  </ChatCollapsibleCard>
</template>

<style scoped>
.chat-terminal__batch {
  font-size: 11px;
  color: var(--aicss-muted);
}

.chat-terminal__badge {
  margin-right: 6px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  color: var(--aicss-muted);
  font-size: 11px;
  line-height: 16px;
}

/* 超软预算提示：长任务仍在跑，但已超过预期时长（只提示，不杀任务） */
.chat-terminal__badge--warn {
  background: var(--aicss-warning-soft);
  color: var(--aicss-warning);
}

.chat-terminal__actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 6px;
}

.chat-terminal__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  margin-bottom: 6px;
  color: var(--aicss-muted);
  font-size: 12px;
}

.chat-terminal__meta-item--error {
  color: var(--aicss-danger);
}

.chat-terminal__command,
.chat-terminal__output {
  margin: 0 0 6px;
  padding: 8px;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.chat-terminal__command {
  border-left: 2px solid var(--aicss-accent);
}

.chat-terminal__output-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
  color: var(--aicss-muted);
  font-size: 12px;
}

.chat-terminal__live {
  color: var(--aicss-accent);
  animation: chat-terminal-live-pulse 1.4s ease infinite;
}

@keyframes chat-terminal-live-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.45;
  }
}

@media (prefers-reduced-motion: reduce) {
  .chat-terminal__live {
    animation: none;
  }
}

.chat-terminal__output {
  max-height: 220px;
  overflow: auto;
}

.chat-terminal__note {
  margin: 0;
  color: var(--aicss-muted);
  font-size: 12px;
  line-height: 1.6;
}
</style>
