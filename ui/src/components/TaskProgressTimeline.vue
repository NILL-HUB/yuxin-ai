<script setup lang="ts">
/**
 * 用户面任务进度时间线（流式对话唯一入口）。
 *
 * 只渲染 `agent_progress` 事件（后端 `internal/core/agent/user_progress.py` 单点构造）：
 * - 任务拆解：口语化步骤清单（plan）；
 * - 主智能体步骤：工具/子任务/记忆召回的中文叙述（tool/subagent/memory）；
 * - 多智能体派发：智能体卡片列表，卡片内是该智能体正在干活的实时明细（dispatch/agent）。
 *
 * 技术细节（CoT、英文工具名、工具参数、原始返回结果）不属于本组件职责，
 * 仍归管理端/调试面的 AgentThought / DeepAgentTimeline。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import AppCard from '@/components/AppCard.vue'
import AppTag from '@/components/AppTag.vue'
import { formatDuration } from '@/utils/duration'
import {
  parseTaskProgressPayload,
  type ChatThought,
  type TaskProgressPayload,
} from '@/views/shared/chat-stream'

const props = withDefaults(
  defineProps<{
    thoughts: Array<Record<string, unknown>>
    loading?: boolean
  }>(),
  { loading: false },
)

const { t } = useI18n()

type ProgressEntry = {
  key: string
  position: number
  payload: TaskProgressPayload
}

type AgentCard = {
  id: string
  name: string
  status: string
  text: string
  details: ProgressEntry[]
}

const STATUS_LABEL_KEYS: Record<string, string> = {
  pending: 'chat.progress.status.pending',
  running: 'chat.progress.status.running',
  success: 'chat.progress.status.success',
  error: 'chat.progress.status.error',
}

// 终态原因 → 口语化说明（后端 reason 契约见 user_progress.py）
const REASON_LABEL_KEYS: Record<string, string> = {
  blocked: 'chat.progress.reason.blocked',
  cancelled: 'chat.progress.reason.cancelled',
  timeout: 'chat.progress.reason.timeout',
  redirected: 'chat.progress.reason.redirected',
  interrupted: 'chat.progress.reason.interrupted',
  replayed: 'chat.progress.reason.replayed',
  error: 'chat.progress.reason.error',
}

const progressEntries = computed<ProgressEntry[]>(() => {
  const byKey = new Map<string, ProgressEntry>()
  props.thoughts.forEach((thought, index) => {
    const payload = parseTaskProgressPayload(
      thought as Pick<ChatThought, 'event' | 'tool_input'>,
    )
    if (!payload) return
    const key = String(payload.event_id || thought.id || `progress-${index}`)
    const position = Number(thought.position ?? index)
    const existing = byKey.get(key)
    // 同一 event_id 只保留最后一条：running → success/error 是原地更新，
    // 落库后刷新时同一事件会有多行（DB 行 id 不同），也按载荷内 event_id 合并
    if (!existing || position >= existing.position) {
      byKey.set(key, { key, position, payload })
    }
  })
  return [...byKey.values()].sort((left, right) => left.position - right.position)
})

const planEntries = computed(() =>
  progressEntries.value.filter(
    (entry) => entry.payload.stage === 'plan' && (entry.payload.steps || []).length > 0,
  ),
)

const memoryEntries = computed(() =>
  progressEntries.value.filter((entry) => entry.payload.stage === 'memory'),
)

const agentDetailEntries = computed(() =>
  progressEntries.value.filter(
    (entry) =>
      ['tool', 'subagent'].includes(String(entry.payload.stage)) &&
      String(entry.payload.agent_id || '') !== '',
  ),
)

const mainStepEntries = computed(() =>
  progressEntries.value.filter(
    (entry) =>
      ['tool', 'subagent'].includes(String(entry.payload.stage)) &&
      String(entry.payload.agent_id || '') === '',
  ),
)

const agentCards = computed<AgentCard[]>(() => {
  const cards = new Map<string, AgentCard>()
  const dispatch = [...progressEntries.value]
    .reverse()
    .find((entry) => entry.payload.stage === 'dispatch')

  const roster = [...(dispatch?.payload.agents || [])].sort(
    (left, right) => Number(left?.order ?? 0) - Number(right?.order ?? 0),
  )
  roster.forEach((agent, index) => {
    const id = String(agent?.id || `agent-${index}`)
    cards.set(id, {
      id,
      name: String(agent?.name || ''),
      status: 'pending',
      text: '',
      details: [],
    })
  })

  for (const entry of progressEntries.value) {
    if (entry.payload.stage !== 'agent') continue
    const id = String(entry.payload.agent_id || '')
    if (!id) continue
    const existing = cards.get(id) || {
      id,
      name: String(entry.payload.agent_name || ''),
      status: 'pending',
      text: '',
      details: [],
    }
    cards.set(id, {
      ...existing,
      name: existing.name || String(entry.payload.agent_name || ''),
      status: String(entry.payload.status || existing.status),
      text: String(entry.payload.text || existing.text || ''),
    })
  }

  for (const entry of agentDetailEntries.value) {
    const id = String(entry.payload.agent_id || '')
    const existing = cards.get(id)
    if (!existing) continue
    existing.details.push(entry)
  }

  return [...cards.values()]
})

const hasContent = computed(
  () =>
    planEntries.value.length > 0 ||
    memoryEntries.value.length > 0 ||
    mainStepEntries.value.length > 0 ||
    agentCards.value.length > 0,
)

const statusLabel = (status: unknown) =>
  t(STATUS_LABEL_KEYS[String(status || '')] || STATUS_LABEL_KEYS.pending)

const statusDotClass = (status: unknown) => `task-progress__dot--${String(status || 'pending')}`

const agentTagVariant = (status: string) => {
  if (status === 'success') return 'success'
  if (status === 'error') return 'danger'
  if (status === 'running') return 'brand'
  return 'neutral'
}

const reasonLabel = (reason: unknown) => {
  const key = REASON_LABEL_KEYS[String(reason || '')]
  return key ? t(key) : ''
}

/** 步骤行文案：口语化叙述（工具中文名由后端解析，绝不出现英文原名）。 */
const stepText = (payload: TaskProgressPayload) => {
  const label = String(payload.tool_label || t('chat.progress.fallbackTool'))
  const status = String(payload.status || 'running')
  if (payload.stage === 'memory') {
    return status === 'running'
      ? t('chat.progress.memoryRunning')
      : t('chat.progress.memorySuccess')
  }
  if (payload.stage === 'subagent') {
    return status === 'running'
      ? t('chat.progress.subagentRunning')
      : t('chat.progress.subagentSuccess')
  }
  if (status === 'success') {
    return t('chat.progress.toolSuccess', { tool: label })
  }
  if (status === 'error') {
    const reason = reasonLabel(payload.reason)
    return reason
      ? t('chat.progress.toolFailedWithReason', { tool: label, reason })
      : t('chat.progress.toolFailed', { tool: label })
  }
  return t('chat.progress.toolRunning', { tool: label })
}

const formatDurationMs = (durationMs: unknown) => {
  const ms = Number(durationMs)
  if (!Number.isFinite(ms) || ms <= 0) return ''
  return formatDuration(ms / 1000, t)
}
</script>

<template>
  <div v-if="hasContent" class="task-progress" data-test="task-progress-timeline">
    <div class="task-progress__header">
      <span class="task-progress__title">{{ t('chat.progress.title') }}</span>
      <AppTag v-if="props.loading" variant="brand">{{ t('chat.progress.inProgress') }}</AppTag>
    </div>

    <!-- 任务拆解：口语化步骤清单 -->
    <div v-for="plan in planEntries" :key="plan.key" class="task-progress__group">
      <div class="task-progress__group-title">{{ t('chat.progress.planTitle') }}</div>
      <ul class="task-progress__steps">
        <li v-for="(step, index) in plan.payload.steps || []" :key="index" class="task-progress__step">
          <span class="task-progress__dot" :class="statusDotClass(step.status)" />
          <span class="task-progress__step-text">{{ step.text }}</span>
          <span class="task-progress__step-status">{{ statusLabel(step.status) }}</span>
        </li>
      </ul>
    </div>

    <!-- 主智能体步骤：工具 / 子任务 / 记忆召回 -->
    <ul
      v-if="memoryEntries.length > 0 || mainStepEntries.length > 0"
      class="task-progress__steps"
    >
      <li v-for="entry in [...memoryEntries, ...mainStepEntries]" :key="entry.key" class="task-progress__step">
        <span class="task-progress__dot" :class="statusDotClass(entry.payload.status)" />
        <span class="task-progress__step-text">{{ stepText(entry.payload) }}</span>
        <span v-if="formatDurationMs(entry.payload.duration_ms)" class="task-progress__duration">
          {{ formatDurationMs(entry.payload.duration_ms) }}
        </span>
      </li>
    </ul>

    <!-- 多智能体派发：智能体卡片列表 + 卡片内实时明细 -->
    <div v-if="agentCards.length > 0" class="task-progress__group">
      <div class="task-progress__group-title">
        {{ t('chat.progress.dispatchTitle', { count: agentCards.length }) }}
      </div>
      <div class="task-progress__agents">
        <AppCard
          v-for="card in agentCards"
          :key="card.id"
          variant="outline"
          padding="small"
          data-test="task-progress-agent-card"
        >
          <template #title>
            <div class="task-progress__agent-head">
              <span class="task-progress__agent-name">{{ card.name }}</span>
              <AppTag :variant="agentTagVariant(card.status)">
                {{ statusLabel(card.status) }}
              </AppTag>
            </div>
          </template>
          <ul v-if="card.details.length > 0" class="task-progress__agent-details">
            <li v-for="detail in card.details" :key="detail.key" class="task-progress__step">
              <span class="task-progress__dot" :class="statusDotClass(detail.payload.status)" />
              <span class="task-progress__step-text">{{ stepText(detail.payload) }}</span>
            </li>
          </ul>
          <div v-if="card.text" class="task-progress__agent-text">{{ card.text }}</div>
        </AppCard>
      </div>
    </div>
  </div>
</template>

<style scoped>
.task-progress {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
}

.task-progress__header {
  display: flex;
  align-items: center;
  gap: 8px;
}

.task-progress__title {
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-muted);
}

.task-progress__group {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.task-progress__group-title {
  font-size: 12px;
  color: var(--aicss-muted);
}

.task-progress__steps {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.task-progress__step {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--aicss-text);
  min-width: 0;
}

.task-progress__step-text {
  min-width: 0;
  overflow-wrap: anywhere;
}

.task-progress__step-status,
.task-progress__duration {
  flex: none;
  font-size: 12px;
  color: var(--aicss-muted);
}

.task-progress__dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--aicss-muted);
}

.task-progress__dot--running {
  background: var(--aicss-accent);
  animation: task-progress-pulse 1.4s ease infinite;
}

.task-progress__dot--success {
  background: var(--aicss-success);
}

.task-progress__dot--error {
  background: var(--aicss-danger);
}

.task-progress__agents {
  display: grid;
  gap: 8px;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
}

.task-progress__agent-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}

.task-progress__agent-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--aicss-text);
  overflow-wrap: anywhere;
}

.task-progress__agent-details {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.task-progress__agent-text {
  font-size: 12px;
  color: var(--aicss-muted);
  overflow-wrap: anywhere;
}

@keyframes task-progress-pulse {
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

@media (prefers-reduced-motion: reduce) {
  .task-progress__dot--running {
    animation: none;
  }
}
</style>
