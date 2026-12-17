<script setup lang="ts">
/**
 * 用户面工作日志（对话 UI 组件层）。
 *
 * 把 `agent_progress` 事件流渲染为**按时间交错的单行日志**：顶部一行状态/用时/步数，
 * 下方每条思考、回忆、步骤、工具、子任务各占一行，点击行展开详情；不再用卡片堆叠
 * 与固定模板旁白。归组逻辑全部在 `@/shared/views/work-log`（唯一权威）。
 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'
import ChatWorkLogRow from './ChatWorkLogRow.vue'
import ChatTaskDetail from './ChatTaskDetail.vue'
import {
  getBackgroundTaskStatus,
  getConversationTaskDetail,
  getConversationTasks,
} from '@/shared/services/assistant-agent'
import {
  buildRunActivity,
  collectProgressEntries,
  formatRunDuration,
  type ProgressEntry,
  type RunActivityStatus,
} from '@/shared/views/chat-progress'
import { buildWorkLogRows } from '@/shared/views/work-log'
import type { TaskProgressPayload } from '@/shared/views/chat-stream'

const props = withDefaults(
  defineProps<{
    thoughts: Array<Record<string, unknown>>
    /** 当前会话 id（任务详情接口需要） */
    conversationId?: string
    /** 当前助手消息 id（历史回放时的 turn_id） */
    messageId?: string
    /** 管理端调试面：工具行展开显示参数/原始结果 */
    technical?: boolean
    /** 任务详情抽屉宽度（移动端传 100vw，桌面保持 560） */
    drawerWidth?: number | string
    /** 消息已停止/中断：仍在 running 的步骤按已取消渲染，避免永远转圈 */
    stopped?: boolean
    /** 本轮是否仍在流式生成（决定细节默认展开） */
    loading?: boolean
    /** 整轮耗时（秒，消息 latency） */
    latency?: number
    /** 最终回答摘要（保留字段，用于标题提示） */
    summary?: string
  }>(),
  {
    technical: false,
    conversationId: '',
    messageId: '',
    drawerWidth: 560,
    stopped: false,
    loading: false,
    latency: 0,
    summary: '',
  },
)

const emit = defineEmits<{ (e: 'send', text: string): void }>()

const { t } = useI18n()

// ── 任务详情（子任务行「查看任务详情」）────────────────────────────────────
const taskDrawerOpen = ref(false)
const taskLoading = ref(false)
const taskError = ref('')
const taskDetail = ref<Record<string, unknown> | null>(null)
const taskDrawerWidth = ref<number | string>(560)

const openTaskDetail = async (taskId: string) => {
  if (!props.conversationId) return
  taskDrawerOpen.value = true
  if (typeof props.drawerWidth === 'number') {
    taskDrawerWidth.value = Math.max(
      320,
      Math.min(props.drawerWidth, window.innerWidth - 16),
    )
  } else {
    taskDrawerWidth.value = props.drawerWidth
  }
  taskLoading.value = true
  taskError.value = ''
  taskDetail.value = null
  try {
    const listResponse = await getConversationTasks(props.conversationId)
    const tasks = (listResponse as { data?: Array<Record<string, unknown>> }).data || []
    const target = tasks.find((item) => String(item.task_id || '') === String(taskId))
    if (!target) {
      taskError.value = t('chat.progress.tasks.empty')
      return
    }
    const detailResponse = await getConversationTaskDetail(
      props.conversationId,
      String(target.id || ''),
    )
    taskDetail.value =
      (detailResponse as { data?: Record<string, unknown> }).data || null
  } catch {
    taskError.value = t('chat.progress.tasks.empty')
  } finally {
    taskLoading.value = false
  }
}

const entries = computed(() =>
  collectProgressEntries(props.thoughts, { stopped: props.stopped }),
)

// ── 后台任务轮询：SSE 结束后行仍能继续更新到终态 ─────────────────────────
const backgroundOverrides = ref<Record<string, Record<string, unknown>>>({})
const finishedTaskIds = ref<Set<string>>(new Set())
const backgroundFailures = new Map<string, number>()
let polling = false
const backgroundPoller = createAdaptivePolling({
  run: () => pollBackgroundTasks(),
  activeMs: 2000,
  idleMs: 8000,
  idleAfter: 3,
})

const effectivePayload = (entry: ProgressEntry): TaskProgressPayload => {
  const taskId = String(entry.payload.task_id || '')
  const override = taskId ? backgroundOverrides.value[taskId] : undefined
  return override ? ({ ...entry.payload, ...override } as TaskProgressPayload) : entry.payload
}

const effectiveEntries = computed<ProgressEntry[]>(() =>
  entries.value.map((entry) => ({ ...entry, payload: effectivePayload(entry) })),
)

const rows = computed(() =>
  buildWorkLogRows(effectiveEntries.value, {
    turnId: props.messageId,
    stopped: props.stopped,
  }),
)

const hasContent = computed(() => rows.value.length > 0)

const activity = computed(() =>
  buildRunActivity(effectiveEntries.value, {
    loading: props.loading,
    stopped: props.stopped,
    latency: props.latency,
    summary: props.summary,
  }),
)

const statusLabel = computed(() => {
  const key = `chat.activity.status.${activity.value.status}`
  const label = t(key)
  return label === key ? t('chat.activity.status.completed') : label
})

const durationText = computed(() =>
  activity.value.durationSeconds > 0
    ? formatRunDuration(activity.value.durationSeconds, t)
    : '',
)
const stepText = computed(() => {
  if (!activity.value.stepCount) return ''
  return t('chat.activity.steps', {
    steps: activity.value.stepCount,
    tools: activity.value.toolCount,
  })
})

// 工作细节默认展开（进行中）；终态默认收起，只留一行状态 + 最终回答
const detailsExpanded = ref(false)
watch(
  () => [props.loading, props.stopped],
  ([loading, stopped]) => {
    detailsExpanded.value = Boolean(loading) && !stopped
  },
  { immediate: true },
)

// 思考耗时：首次出现思考行开始计时，loading 结束时定格（历史消息不显示秒数）
const thoughtEntryCount = computed(
  () =>
    entries.value.filter((entry) => {
      const kind = String(entry.payload.row_kind || entry.payload.stage || '')
      const narrationKind = String(entry.payload.narration?.kind || '')
      return kind === 'thought' || narrationKind === 'thought'
    }).length,
)
const reasoningStartedAt = ref<number | null>(null)
const reasoningDuration = ref(0)
watch(
  () => thoughtEntryCount.value,
  (count) => {
    if (count > 0 && reasoningStartedAt.value === null) {
      reasoningStartedAt.value = Date.now()
    }
  },
  { immediate: true },
)
watch(
  () => props.loading,
  (loading) => {
    if (!loading && reasoningStartedAt.value !== null) {
      reasoningDuration.value = Math.max(
        1,
        Math.round((Date.now() - reasoningStartedAt.value) / 1000),
      )
      reasoningStartedAt.value = null
    }
  },
)

const runningBackgroundTaskIds = computed(() => {
  const ids = new Set<string>()
  for (const entry of effectiveEntries.value) {
    const payload = entry.payload
    const taskId = String(payload.task_id || '')
    if (
      payload.background
      && taskId
      && String(payload.status) === 'running'
      && !finishedTaskIds.value.has(taskId)
    ) {
      ids.add(taskId)
    }
  }
  return [...ids]
})

const pollBackgroundTasks = async (): Promise<boolean> => {
  if (polling) return false
  const taskIds = runningBackgroundTaskIds.value
  if (!taskIds.length) return false
  polling = true
  const before = JSON.stringify(backgroundOverrides.value)
  try {
    await Promise.all(
      taskIds.map(async (taskId) => {
        try {
          const resp = await getBackgroundTaskStatus(taskId)
          const data = resp.data
          if (data?.ok && data.progress) {
            backgroundOverrides.value = {
              ...backgroundOverrides.value,
              [taskId]: data.progress as Record<string, unknown>,
            }
            if (String(data.progress.status) !== 'running') {
              finishedTaskIds.value = new Set([...finishedTaskIds.value, taskId])
            }
            backgroundFailures.delete(taskId)
          }
        } catch {
          const failures = (backgroundFailures.get(taskId) || 0) + 1
          backgroundFailures.set(taskId, failures)
          if (failures >= 3) {
            finishedTaskIds.value = new Set([...finishedTaskIds.value, taskId])
          }
        }
      }),
    )
  } finally {
    polling = false
  }
  return JSON.stringify(backgroundOverrides.value) !== before
}

const ensureBackgroundPolling = () => {
  if (runningBackgroundTaskIds.value.length && !backgroundPoller.isRunning()) {
    backgroundPoller.start()
  } else if (!runningBackgroundTaskIds.value.length && backgroundPoller.isRunning()) {
    backgroundPoller.stop()
  }
}

watch(runningBackgroundTaskIds, ensureBackgroundPolling, { immediate: true })
onUnmounted(() => {
  backgroundPoller.stop()
})
</script>

<template>
  <div v-if="hasContent" class="chat-worklog" data-test="chat-worklog">
    <button
      type="button"
      class="chat-worklog__summary"
      data-test="chat-worklog-summary"
      :aria-expanded="detailsExpanded"
      @click="detailsExpanded = !detailsExpanded"
    >
      <span
        class="chat-worklog__dot"
        :class="`is-${activity.status as RunActivityStatus}`"
        aria-hidden="true"
      />
      <span class="chat-worklog__status" :class="`is-${activity.status}`">
        {{ statusLabel }}
      </span>
      <span v-if="durationText" class="chat-worklog__meta">
        {{ t('chat.activity.duration', { duration: durationText }) }}
      </span>
      <span v-if="stepText" class="chat-worklog__meta">{{ stepText }}</span>
      <span class="chat-worklog__spacer" />
      <span class="chat-worklog__hint">
        {{ detailsExpanded ? t('chat.activity.hideDetails') : t('chat.activity.showDetails') }}
      </span>
      <svg
        class="chat-worklog__chevron"
        :class="{ 'is-open': detailsExpanded }"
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

    <div class="chat-worklog__stopped" v-if="stopped">
      {{ t('chat.worklog.stoppedHint') }}
    </div>

    <div v-show="detailsExpanded" class="chat-worklog__rows" data-test="chat-worklog-rows">
      <ChatWorkLogRow
        v-for="row in rows"
        :key="row.id"
        :row="row"
        :technical="technical"
        :reasoning-duration-seconds="reasoningDuration"
        @send="(text: string) => emit('send', text)"
        @open="openTaskDetail"
      />
    </div>

    <a-drawer
      v-model:visible="taskDrawerOpen"
      :width="taskDrawerWidth"
      :footer="false"
      :title="t('chat.progress.tasks.title')"
      unmount-on-close
    >
      <ChatTaskDetail
        :detail="taskDetail"
        :loading="taskLoading"
        :error="taskError"
      />
    </a-drawer>
  </div>
</template>

<style scoped>
.chat-worklog {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  min-width: 0;
}
.chat-worklog__summary {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 3px 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--aicss-muted);
  font: inherit;
  font-size: 12px;
  line-height: 20px;
  text-align: left;
  cursor: pointer;
}
.chat-worklog__summary:hover {
  background: var(--aicss-surface-2);
}
.chat-worklog__dot {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--aicss-success);
}
.chat-worklog__dot.is-failed {
  background: var(--aicss-danger);
}
.chat-worklog__dot.is-stopped {
  background: var(--aicss-warning);
}
.chat-worklog__dot.is-running {
  background: var(--aicss-accent);
  animation: chat-worklog-pulse 1.2s ease-in-out infinite;
}
.chat-worklog__status {
  flex: 0 0 auto;
  font-weight: 700;
  color: var(--aicss-text);
}
.chat-worklog__status.is-failed {
  color: var(--aicss-danger);
}
.chat-worklog__status.is-stopped {
  color: var(--aicss-warning);
}
.chat-worklog__meta {
  flex: 0 0 auto;
  color: var(--aicss-muted);
}
.chat-worklog__spacer {
  flex: 1 1 auto;
  min-width: 0;
}
.chat-worklog__hint {
  flex: 0 0 auto;
  font-size: 11px;
  color: var(--aicss-muted);
}
.chat-worklog__chevron {
  flex: 0 0 auto;
  width: 12px;
  height: 12px;
  transition: transform 0.16s ease;
}
.chat-worklog__chevron.is-open {
  transform: rotate(180deg);
}
.chat-worklog__stopped {
  padding: 0 6px;
  color: var(--aicss-warning);
  font-size: 12px;
  line-height: 18px;
}
.chat-worklog__rows {
  display: flex;
  flex-direction: column;
  gap: 1px;
  width: 100%;
  min-width: 0;
}
@media (max-width: 640px) {
  .chat-worklog__hint {
    display: none;
  }
}
@keyframes chat-worklog-pulse {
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
