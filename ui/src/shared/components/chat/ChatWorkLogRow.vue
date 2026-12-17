<script setup lang="ts">
/**
 * 行式工作日志的单行条目。
 *
 * 一行只讲一件事：思考 / 回忆 / 步骤 / 工具 / 子任务；默认收起，点击展开
 * 详情。交互型特例（需要用户澄清/登录、磁盘作业面板）保留原功能组件，
 * 其余步骤不再用卡片堆叠。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import ChatToolCallCard from './ChatToolCallCard.vue'
import ChatDiskToolCard from './ChatDiskToolCard.vue'
import type { WorkLogRow, WorkLogStatus } from '@/shared/views/work-log'
import { formatRunDuration } from '@/shared/views/chat-progress'

defineOptions({ name: 'ChatWorkLogRow' })

const props = withDefaults(
  defineProps<{
    row: WorkLogRow
    technical?: boolean
    /** 历史消息无服务端耗时时，思考行用组件测得的时长兜底展示 */
    reasoningDurationSeconds?: number
  }>(),
  { technical: false, reasoningDurationSeconds: 0 },
)

const emit = defineEmits<{
  (e: 'send', text: string): void
  (e: 'open', taskId: string): void
}>()

const { t } = useI18n()

const payload = computed(() => props.row.payload)
const kind = computed(() => String(props.row.kind || 'progress'))
const status = computed<WorkLogStatus>(() => props.row.status)
const isThought = computed(() => kind.value === 'thought')
const isSubagent = computed(() => kind.value === 'subagent')

const title = computed(() => {
  switch (kind.value) {
    case 'thought':
      return status.value === 'running'
        ? t('chat.worklog.thinking')
        : t('chat.worklog.thought')
    case 'memory':
      return t('chat.worklog.memory')
    case 'plan':
      return t('chat.worklog.plan')
    case 'subagent':
      return props.row.agentName
        ? `${t('chat.worklog.subagent')} · ${props.row.agentName}`
        : t('chat.worklog.subagent')
    case 'ask':
      return t('chat.worklog.ask')
    case 'tool':
      return String(
        payload.value.tool_label || payload.value.narration?.tool_label || '',
      ).trim() || t('chat.worklog.tool')
    default:
      return String(payload.value.tool_label || props.row.kind || t('chat.worklog.tool'))
  }
})

const statusLabel = computed(() => {
  if (status.value === 'error') return t('chat.progress.status.error')
  if (status.value === 'cancelled') return t('chat.progress.status.cancelled')
  return ''
})

const thoughtText = computed(() => {
  const seen = new Set<string>()
  const lines: string[] = []
  for (const entry of props.row.entries) {
    const text = String(entry.payload.narration?.text || '').trim()
    if (!text || seen.has(text)) continue
    seen.add(text)
    lines.push(text)
  }
  if (!lines.length) {
    const text = String(payload.value.narration?.text || '').trim()
    if (text) lines.push(text)
  }
  return lines.join('\n')
})

const compactLine = (value: string, limit = 180): string => {
  const plain = value
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/[#>*_`~|]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  return plain.length > limit ? `${plain.slice(0, limit)}…` : plain
}

const planSteps = computed(() => payload.value.steps || [])
const planDone = computed(
  () => planSteps.value.filter((step) => String(step.status || '') === 'success').length,
)

const memoryCount = computed(() => {
  const items = payload.value.narration?.memory_items || []
  return items.filter((item) => String(item || '').trim()).length
})

const summaryText = computed(() => {
  switch (kind.value) {
    case 'thought':
      return compactLine(thoughtText.value)
    case 'memory':
      return memoryCount.value > 0
        ? t('chat.worklog.memoryCount', { count: memoryCount.value })
        : ''
    case 'plan':
      return planSteps.value.length
        ? t('chat.worklog.planProgress', {
            done: planDone.value,
            total: planSteps.value.length,
          })
        : ''
    case 'subagent':
      return props.row.children.length
        ? t('chat.worklog.subagentSteps', { count: props.row.children.length })
        : ''
    case 'ask':
      return ''
    case 'tool': {
      const summary = String(payload.value.summary || '').trim()
      if (summary) return summary
      const command = String(payload.value.command || '').split('\n')[0].trim()
      return command || ''
    }
    default:
      return String(payload.value.summary || payload.value.text || '').trim()
  }
})

const durationText = computed(() => {
  if (
    isThought.value
    && status.value !== 'running'
    && !props.row.durationMs
    && props.reasoningDurationSeconds > 0
  ) {
    return formatRunDuration(props.reasoningDurationSeconds, t)
  }
  if (props.row.durationMs > 0) {
    return formatRunDuration(Math.max(1, Math.round(props.row.durationMs / 1000)), t)
  }
  return ''
})

const taskId = computed(() => String(payload.value.task_id || ''))
const isBackground = computed(() => Boolean(payload.value.background))
const canStop = computed(
  () => isBackground.value && status.value === 'running' && Boolean(taskId.value),
)
const canContinue = computed(
  () =>
    isBackground.value
    && Boolean(taskId.value)
    && (status.value === 'success' || status.value === 'error'),
)
const stopTask = () => {
  if (!canStop.value) return
  emit('send', t('chat.progress.terminal.stopCommand', { taskId: taskId.value }))
}
const continueTask = () => {
  if (!canContinue.value) return
  emit('send', t('chat.progress.terminal.continueCommand', { taskId: taskId.value }))
}

const metaItems = computed(() => {
  const items: Array<{ text: string; error?: boolean }> = []
  if (payload.value.cwd) {
    items.push({ text: `${t('chat.progress.terminal.cwd')}：${payload.value.cwd}` })
  }
  if (payload.value.shell) {
    items.push({ text: `${t('chat.progress.terminal.shell')}：${payload.value.shell}` })
  }
  if (payload.value.exit_code !== undefined) {
    items.push({
      text: t('chat.progress.terminal.exitCode', { code: payload.value.exit_code }),
      error: Number(payload.value.exit_code) !== 0,
    })
  }
  return items
})

const hasBody = computed(() => {
  switch (kind.value) {
    case 'thought':
      return Boolean(thoughtText.value)
    case 'plan':
      return planSteps.value.length > 0
    case 'subagent':
      return props.row.children.length > 0 || Boolean(props.row.text)
    case 'memory':
      return false
    case 'ask':
      return false
    default:
      return Boolean(
        payload.value.command
        || payload.value.output_preview
        || payload.value.cwd
        || payload.value.shell
        || payload.value.exit_code !== undefined
        || payload.value.detail
        || canStop.value
        || canContinue.value,
      )
  }
})

const expanded = ref(
  Boolean(
    (isSubagent.value && status.value === 'running' && props.row.children.length > 0)
    || (isBackground.value && status.value === 'running')
    || payload.value.disk_card,
  ),
)

const toggle = () => {
  if (!hasBody.value) return
  expanded.value = !expanded.value
}

const stepMark = (raw?: string): string => {
  const value = String(raw || '')
  if (value === 'success') return '✓'
  if (value === 'error') return '✕'
  if (value === 'running') return '…'
  return '○'
}
</script>

<template>
  <div
    class="worklog-row"
    :class="[`is-${status}`, `is-${kind}`]"
    :data-test="'worklog-row'"
    :data-kind="kind"
    :data-status="status"
  >
    <div class="worklog-row__head">
      <button
        type="button"
        class="worklog-row__trigger"
        :aria-expanded="hasBody ? expanded : undefined"
        :aria-label="hasBody ? `${title} ${summaryText}`.trim() : undefined"
        @click="toggle"
      >
        <span class="worklog-row__dot" aria-hidden="true" />
        <span
          class="worklog-row__title"
          :class="{ 'is-thinking': isThought && status === 'running' }"
        >{{ title }}</span>
        <span v-if="row.repeat > 1" class="worklog-row__repeat" data-test="worklog-repeat">
          ×{{ row.repeat }}
        </span>
        <span v-if="summaryText" class="worklog-row__summary">{{ summaryText }}</span>
        <span v-if="statusLabel" class="worklog-row__status">{{ statusLabel }}</span>
        <span v-if="durationText" class="worklog-row__duration">{{ durationText }}</span>
        <svg
          v-if="hasBody"
          class="worklog-row__chevron"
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
      <slot name="extra" />
    </div>

    <div v-if="hasBody && expanded" class="worklog-row__body" data-test="worklog-row-body">
      <template v-if="kind === 'thought'">
        <MarkdownContent
          :content="thoughtText"
          variant="compact"
          class="worklog-row__markdown"
          data-test="worklog-thought-text"
        />
      </template>
      <template v-else-if="kind === 'plan'">
        <ul class="worklog-row__plan">
          <li
            v-for="(step, index) in planSteps"
            :key="index"
            class="worklog-row__plan-item"
            :class="`is-${step.status || 'pending'}`"
          >
            <span class="worklog-row__plan-mark">{{ stepMark(step.status) }}</span>
            <span>{{ step.text }}</span>
          </li>
        </ul>
      </template>
      <template v-else-if="kind === 'subagent'">
        <MarkdownContent
          v-if="row.text"
          :content="row.text"
          variant="compact"
          class="worklog-row__markdown"
        />
        <div v-if="row.children.length" class="worklog-row__children">
          <ChatWorkLogRow
            v-for="child in row.children"
            :key="child.id"
            :row="child"
            :technical="technical"
            :reasoning-duration-seconds="reasoningDurationSeconds"
            @send="(text: string) => emit('send', text)"
            @open="(taskId: string) => emit('open', taskId)"
          />
        </div>
        <div v-if="row.agentId && row.children.length" class="worklog-row__subagent-actions">
          <AppButton
            variant="text"
            size="mini"
            data-test="worklog-open-task"
            @click="emit('open', row.agentId)"
          >
            {{ t('chat.progress.tasks.open') }}
          </AppButton>
        </div>
      </template>
      <template v-else>
        <div v-if="metaItems.length" class="worklog-row__meta-line">
          <span
            v-for="(item, index) in metaItems"
            :key="index"
            :class="{ 'is-error': item.error }"
          >{{ item.text }}</span>
        </div>
        <div v-if="payload.background || canStop || canContinue" class="worklog-row__actions">
          <AppButton
            v-if="canStop"
            variant="danger"
            size="mini"
            data-test="worklog-stop"
            @click="stopTask"
          >
            {{ t('chat.progress.terminal.stop') }}
          </AppButton>
          <AppButton
            v-else-if="canContinue"
            variant="primary"
            size="mini"
            data-test="worklog-continue"
            @click="continueTask"
          >
            {{ t('chat.progress.terminal.continue') }}
          </AppButton>
          <span class="worklog-row__note">
            {{ t('chat.progress.terminal.taskId') }}：{{ taskId }}
          </span>
        </div>
        <pre v-if="payload.command" class="worklog-row__code">{{ payload.command }}</pre>
        <template v-if="payload.output_preview">
          <div class="worklog-row__output-head">
            <span>{{ t('chat.progress.terminal.output') }}</span>
            <span
              v-if="payload.partial || status === 'running'"
              class="worklog-row__live"
              data-test="worklog-terminal-live"
            >
              {{ t('chat.progress.terminal.live') }}
            </span>
          </div>
          <pre class="worklog-row__code" data-test="worklog-terminal-output">{{ payload.output_preview }}</pre>
          <div v-if="payload.output_truncated" class="worklog-row__note">
            {{ t('chat.progress.terminal.outputTruncated') }}
          </div>
        </template>
        <p v-if="payload.detail" class="worklog-row__note">{{ payload.detail }}</p>
      </template>
    </div>

    <!-- 交互型特例：需要用户当场确认/登录的动作，保留既有交互能力 -->
    <div v-if="payload.user_action" class="worklog-row__action">
      <ChatToolCallCard
        :payload="payload"
        :technical="technical"
        :repeat="row.repeat"
        @send="(text: string) => emit('send', text)"
      />
    </div>
    <div v-if="payload.disk_card" class="worklog-row__disk">
      <ChatDiskToolCard
        :payload="payload"
        @send="(text: string) => emit('send', text)"
      />
    </div>
  </div>
</template>

<style scoped>
.worklog-row {
  display: flex;
  flex-direction: column;
  min-width: 0;
  width: 100%;
}
.worklog-row__head {
  display: flex;
  align-items: center;
  min-width: 0;
  width: 100%;
}
.worklog-row__trigger {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 1 1 auto;
  min-width: 0;
  width: 100%;
  padding: 3px 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--aicss-text-2);
  font: inherit;
  font-size: 12.5px;
  line-height: 20px;
  text-align: left;
  cursor: pointer;
}
.worklog-row__trigger[aria-expanded] {
  cursor: pointer;
}
.worklog-row__trigger:hover {
  background: var(--aicss-surface-2);
}
.worklog-row__dot {
  flex: 0 0 auto;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--aicss-muted);
}
.worklog-row.is-success .worklog-row__dot {
  background: var(--aicss-success);
}
.worklog-row.is-error .worklog-row__dot {
  background: var(--aicss-danger);
}
.worklog-row.is-cancelled .worklog-row__dot {
  background: var(--aicss-warning);
}
.worklog-row.is-running .worklog-row__dot {
  background: var(--aicss-accent);
  animation: worklog-row-pulse 1.2s ease-in-out infinite;
}
.worklog-row.is-pending .worklog-row__dot {
  background: var(--aicss-border-strong);
}
.worklog-row__title {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 46%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
  color: var(--aicss-text);
}
.worklog-row.is-thought .worklog-row__title,
.worklog-row.is-memory .worklog-row__title {
  color: var(--aicss-muted);
  font-weight: 500;
}
.worklog-row__title.is-thinking {
  background: linear-gradient(
    90deg,
    var(--aicss-muted),
    var(--aicss-accent),
    var(--aicss-muted)
  );
  background-size: 200% 100%;
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  animation: worklog-row-shimmer 1.6s linear infinite;
}
.worklog-row__repeat {
  flex: 0 0 auto;
  color: var(--aicss-muted);
  font-size: 12px;
}
.worklog-row__summary {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aicss-muted);
  font-size: 12px;
}
.worklog-row.is-error .worklog-row__summary {
  color: var(--aicss-text-2);
}
.worklog-row__status {
  flex: 0 0 auto;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--aicss-danger);
}
.worklog-row.is-cancelled .worklog-row__status {
  color: var(--aicss-warning);
}
.worklog-row__duration {
  flex: 0 0 auto;
  font-size: 11.5px;
  color: var(--aicss-muted);
  font-variant-numeric: tabular-nums;
}
.worklog-row__chevron {
  flex: 0 0 auto;
  width: 12px;
  height: 12px;
  color: var(--aicss-muted);
  transition: transform 0.16s ease;
}
.worklog-row__chevron.is-open {
  transform: rotate(180deg);
}
.worklog-row__body {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 2px 0 6px 18px;
  padding: 6px 8px;
  border-left: 1px solid var(--aicss-border);
  min-width: 0;
}
.worklog-row__children {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  margin-left: -4px;
}
.worklog-row__markdown {
  min-width: 0;
}
.worklog-row__markdown :deep(.markdown-body) {
  color: var(--aicss-text-2);
  font-size: 12.5px !important;
  line-height: 1.6;
}
.worklog-row__markdown :deep(.markdown-body > :first-child) {
  margin-top: 0;
}
.worklog-row__markdown :deep(.markdown-body > :last-child) {
  margin-bottom: 0;
}
.worklog-row__plan {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: 12.5px;
  color: var(--aicss-text-2);
}
.worklog-row__plan-item {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  line-height: 1.55;
}
.worklog-row__plan-mark {
  flex: 0 0 auto;
  width: 12px;
  color: var(--aicss-muted);
}
.worklog-row__plan-item.is-success .worklog-row__plan-mark {
  color: var(--aicss-success);
}
.worklog-row__plan-item.is-error .worklog-row__plan-mark {
  color: var(--aicss-danger);
}
.worklog-row__subagent-actions {
  display: flex;
  justify-content: flex-start;
}
.worklog-row__meta-line {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  font-size: 11.5px;
  color: var(--aicss-muted);
}
.worklog-row__meta-line .is-error {
  color: var(--aicss-danger);
}
.worklog-row__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.worklog-row__code {
  margin: 0;
  padding: 6px 8px;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  max-height: 220px;
  overflow-y: auto;
}
.worklog-row__output-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11.5px;
  color: var(--aicss-muted);
}
.worklog-row__live {
  color: var(--aicss-accent-text);
}
.worklog-row__note {
  margin: 0;
  font-size: 11.5px;
  color: var(--aicss-muted);
}
.worklog-row__action,
.worklog-row__disk {
  margin: 2px 0 6px 18px;
  min-width: 0;
}
@keyframes worklog-row-pulse {
  0%,
  100% {
    opacity: 1;
    transform: scale(1);
  }
  50% {
    opacity: 0.4;
    transform: scale(0.82);
  }
}
@keyframes worklog-row-shimmer {
  from {
    background-position: 0% 0;
  }
  to {
    background-position: -200% 0;
  }
}
@media (max-width: 640px) {
  .worklog-row__summary {
    display: none;
  }
}
</style>
