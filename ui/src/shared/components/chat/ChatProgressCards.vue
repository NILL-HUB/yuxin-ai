<script setup lang="ts">
/**
 * 进度卡片装配器（对话 UI 组件层）。
 *
 * 把 `agent_progress` 事件流渲染为 ZCode 风格的内联折叠卡：
 * 任务清单（plan）→ 主智能体步骤（tool/subagent/memory）→ 子代理卡片（agent）。
 * 归组与合并逻辑在 `@/shared/views/chat-progress`（单一权威），本组件只负责渲染。
 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import ChatTodoCard from './ChatTodoCard.vue'
import ChatStepCard from './ChatStepCard.vue'
import ChatAgentCard from './ChatAgentCard.vue'
import ChatDiskToolCard from './ChatDiskToolCard.vue'
import ChatNarration from './ChatNarration.vue'
import ChatTaskOverview from './ChatTaskOverview.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import {
  getBackgroundTaskStatus,
  getConversationTaskDetail,
  getConversationTasks,
} from '@/shared/services/assistant-agent'
import {
  collectProgressEntries,
  groupProgressEntries,
  type ProgressEntry,
} from '@/shared/views/chat-progress'
import type { TaskProgressPayload } from '@/shared/views/chat-stream'

const props = withDefaults(
  defineProps<{
    thoughts: Array<Record<string, unknown>>
    /** 当前会话 id（任务详情接口需要） */
    conversationId?: string
    /** 管理端调试面：工具卡展开显示参数/原始结果 */
    technical?: boolean
    /** 任务详情抽屉宽度（移动端传 100vw，桌面保持 560） */
    drawerWidth?: number | string
  }>(),
  { technical: false, conversationId: '', drawerWidth: 560 },
)

/** 磁盘卡按钮 → 一条对话指令（由上层转成用户消息发回给小钰）。 */
const emit = defineEmits<{ (e: 'send', text: string): void }>()

const { t } = useI18n()

// ── 任务详情（只读回看）────────────────────────────────────────────────────
// 子任务卡片上的「查看任务详情」：先按 task_id 找 task_session，再取详情。
// inline 任务从父消息轨迹回看；detached 任务额外返回子会话消息。
const taskDrawerOpen = ref(false)
const taskLoading = ref(false)
const taskError = ref('')
const taskDetail = ref<Record<string, unknown> | null>(null)

const openTaskDetail = async (taskId: string) => {
  if (!props.conversationId) return
  taskDrawerOpen.value = true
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

const taskTrace = computed(() => {
  const rows = (taskDetail.value?.trace as Array<Record<string, unknown>>) || []
  return rows
    .filter((row) => row.thought || row.observation)
    .slice(-100)
})

const taskMessages = computed(
  () => (taskDetail.value?.messages as Array<Record<string, unknown>>) || [],
)

const taskMeta = computed(
  () => (taskDetail.value?.task as Record<string, unknown>) || {},
)

const entries = computed(() => collectProgressEntries(props.thoughts))
const grouped = computed(() => groupProgressEntries(entries.value))

/** 新数据带 narration（具体偏好/口语叙述）；老数据的 memory 事件回退到通用文案。 */
const hasMemoryNarration = computed(() =>
  grouped.value.memoryEntries.some(
    (entry) => String(entry.payload.narration?.kind || '') === 'memory',
  ),
)

const memoryLines = computed(() =>
  hasMemoryNarration.value
    ? []
    : grouped.value.memoryEntries.map((entry) => ({
        key: entry.key,
        status: String(entry.payload.status || 'running'),
        text:
          String(entry.payload.status || '') === 'running'
            ? t('chat.progress.memoryRunning')
            : t('chat.progress.memorySuccess'),
      })),
)

const narrationEntries = computed(() =>
  entries.value.filter((entry) => String(entry.payload.narration?.kind || '')),
)

const hasContent = computed(
  () =>
    narrationEntries.value.length > 0 ||
    grouped.value.planEntries.length > 0 ||
    memoryLines.value.length > 0 ||
    grouped.value.mainStepEntries.length > 0 ||
    grouped.value.agentCards.length > 0,
)

// ── 后台任务轮询：SSE 结束后卡片仍能继续更新到终态 ──────────────────────────
//
// 后台任务可能在本轮回答结束之后才完成（那时 SSE 已关闭）。这里对仍在运行的
// 后台卡按 2s 轮询 `/assistant-agent/background-tasks/<task_id>`，把返回的同构
// progress 载荷合并到卡片上；完成后停止轮询。刷新页面时终态已由后端补写入消息，
// 即使不在页面上也不会丢结果。
const backgroundOverrides = ref<Record<string, Record<string, unknown>>>({})
const finishedTaskIds = ref<Set<string>>(new Set())
const backgroundFailures = new Map<string, number>()
let pollTimer: ReturnType<typeof setInterval> | null = null
let polling = false

const effectivePayload = (entry: ProgressEntry): TaskProgressPayload => {
  const taskId = String(entry.payload.task_id || '')
  const override = taskId ? backgroundOverrides.value[taskId] : undefined
  return override ? ({ ...entry.payload, ...override } as TaskProgressPayload) : entry.payload
}

const effectiveEntries = computed<ProgressEntry[]>(() =>
  entries.value.map((entry) => ({ ...entry, payload: effectivePayload(entry) })),
)

const runningBackgroundTaskIds = computed(() => {
  const ids = new Set<string>()
  for (const entry of effectiveEntries.value) {
    const payload = entry.payload
    const taskId = String(payload.task_id || '')
    if (
      payload.background &&
      taskId &&
      String(payload.status) === 'running' &&
      !finishedTaskIds.value.has(taskId)
    ) {
      ids.add(taskId)
    }
  }
  return [...ids]
})

const pollBackgroundTasks = async () => {
  if (polling) return
  const taskIds = runningBackgroundTaskIds.value
  if (!taskIds.length) return
  polling = true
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
          // 连续失败（任务过期/设备离线）就停止轮询，避免页面常驻时无限重试
          if (failures >= 3) {
            finishedTaskIds.value = new Set([...finishedTaskIds.value, taskId])
          }
        }
      }),
    )
  } finally {
    polling = false
  }
}

const ensureBackgroundPolling = () => {
  if (runningBackgroundTaskIds.value.length && !pollTimer) {
    pollTimer = setInterval(() => void pollBackgroundTasks(), 2000)
    void pollBackgroundTasks()
  } else if (!runningBackgroundTaskIds.value.length && pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

watch(runningBackgroundTaskIds, ensureBackgroundPolling, { immediate: true })
onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer)
  pollTimer = null
})
</script>

<template>
  <div v-if="hasContent" class="chat-progress-cards" data-test="chat-progress-cards">
    <!-- 第一人称叙述层：思考/记忆/计划/执行/汇报/调整（口语化，卡片只做证据） -->
    <ChatNarration :entries="effectiveEntries" />

    <!-- 总览条：进行中 / 子代理并行数 / 步骤完成度（数据全部来自既有进度事件） -->
    <ChatTaskOverview :entries="effectiveEntries" />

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
      <ChatStepCard
        v-else
        :payload="effectivePayload(entry)"
        :technical="props.technical"
        :show-stop="true"
        @send="(text: string) => emit('send', text)"
      />
    </template>

    <ChatAgentCard
      v-for="card in grouped.agentCards"
      :key="card.id"
      :card="card"
      :technical="props.technical"
      @open="openTaskDetail"
    />

    <a-drawer
      v-model:visible="taskDrawerOpen"
      :width="drawerWidth"
      :footer="false"
      :title="t('chat.progress.tasks.title')"
      unmount-on-close
    >
      <div v-if="taskLoading" class="chat-task-detail__hint">
        {{ t('chat.progress.tasks.loading') }}
      </div>
      <AppEmpty v-else-if="taskError" variant="inline" :title="taskError" />
      <div v-else-if="taskDetail" class="chat-task-detail">
        <div class="chat-task-detail__meta">
          <strong>{{ taskMeta.agent_name || taskMeta.task_id }}</strong>
          <span>{{ taskMeta.status }} · {{ taskMeta.summary }}</span>
        </div>
        <section v-if="taskMessages.length">
          <h4>{{ t('chat.progress.tasks.messages') }}</h4>
          <article
            v-for="item in taskMessages"
            :key="String(item.id)"
            class="chat-task-detail__message"
          >
            <p v-if="item.query">{{ item.query }}</p>
            <p v-if="item.answer">{{ item.answer }}</p>
          </article>
        </section>
        <section v-if="taskTrace.length">
          <h4>{{ t('chat.progress.tasks.trace') }}</h4>
          <p
            v-for="(row, index) in taskTrace"
            :key="index"
            class="chat-task-detail__trace"
          >
            {{ row.thought || row.observation }}
          </p>
        </section>
      </div>
    </a-drawer>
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
.chat-task-detail__trace {
  margin: 6px 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
