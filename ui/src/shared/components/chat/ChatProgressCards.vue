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
import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'
import ChatTodoCard from './ChatTodoCard.vue'
import ChatStepCard from './ChatStepCard.vue'
import ChatAgentCard from './ChatAgentCard.vue'
import ChatDiskToolCard from './ChatDiskToolCard.vue'
import ChatNarration from './ChatNarration.vue'
import ChatReasoningBlock from './ChatReasoningBlock.vue'
import ChatRunActivityCapsule from './ChatRunActivityCapsule.vue'
import ChatTaskDetail from './ChatTaskDetail.vue'
import ChatTaskOverview from './ChatTaskOverview.vue'
import {
  getBackgroundTaskStatus,
  getConversationTaskDetail,
  getConversationTasks,
} from '@/shared/services/assistant-agent'
import {
  buildProgressTimeline,
  buildRunActivity,
  collectProgressEntries,
  extractReasoningEntries,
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
    /** 消息已停止/中断：仍在 running 的步骤按已取消渲染，避免永远转圈 */
    stopped?: boolean
    /** 本轮是否仍在流式生成（决定活动胶囊「执行中」与细节默认展开） */
    loading?: boolean
    /** 整轮耗时（秒，消息 latency） */
    latency?: number
    /** 最终回答摘要（活动胶囊展示） */
    summary?: string
  }>(),
  {
    technical: false,
    conversationId: '',
    drawerWidth: 560,
    stopped: false,
    loading: false,
    latency: 0,
    summary: '',
  },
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
/** 抽屉宽度按视口收敛：组件窗口（约 616px）里固定 560 会贴边，长内容也挤 */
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


// 记忆召回的用户面表达**只有一处**：ChatNarration 的 memory 叙述行
// （带真实条目时才显示）。这里不再有「已回忆相关信息」的通用回退文案——
// 2026-11-15 NILL 实测：后端无内容时也发过一个空 memory 帧，前端据此显示
// 「已回忆相关信息」，而正文根本没用到记忆，读起来像人机复读。

const entries = computed(() =>
  collectProgressEntries(props.thoughts, { stopped: props.stopped }),
)
const grouped = computed(() => groupProgressEntries(entries.value, { stopped: props.stopped }))

// ── 后台任务轮询：SSE 结束后卡片仍能继续更新到终态 ──────────────────────────
//
// 后台任务可能在本轮回答结束之后才完成（那时 SSE 已关闭）。这里对仍在运行的
// 后台卡按 2s 轮询 `/assistant-agent/background-tasks/<task_id>`，把返回的同构
// progress 载荷合并到卡片上；完成后停止轮询。刷新页面时终态已由后端补写入消息，
// 即使不在页面上也不会丢结果。
const backgroundOverrides = ref<Record<string, Record<string, unknown>>>({})
const finishedTaskIds = ref<Set<string>>(new Set())
const backgroundFailures = new Map<string, number>()
let polling = false
// 只在有 running 后台任务时启动；2s 起，连续无变化退到 8s；页面隐藏暂停。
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

// 时间线：叙述与工具按顺序交替，同一批工具不再出现两份（叙述层 + 步骤卡）
const timeline = computed(() => buildProgressTimeline(effectiveEntries.value))
// 思考行独立于工具时间线（ZCode reasoning 行）：不和技术细节混排
const reasoningEntries = computed(() => extractReasoningEntries(effectiveEntries.value))
const hasContent = computed(
  () =>
    timeline.value.length > 0 ||
    grouped.value.agentCards.length > 0 ||
    reasoningEntries.value.length > 0,
)

// 活动胶囊（完成卡）：状态 / 用时 / 步数 / 摘要，全部来自既有事件与消息字段
const activity = computed(() =>
  buildRunActivity(effectiveEntries.value, {
    loading: props.loading,
    stopped: props.stopped,
    latency: props.latency,
    summary: props.summary,
  }),
)

// 工作细节默认展开（进行中）；终态默认收起，只留「完成胶囊 + 最终回答」
const detailsExpanded = ref(true)
watch(
  () => [props.loading, props.stopped],
  ([loading, stopped]) => {
    detailsExpanded.value = Boolean(loading) && !stopped
  },
  { immediate: true },
)

// 思考耗时：首次出现思考行开始计时，loading 结束时定格（历史消息不显示秒数）
const reasoningStartedAt = ref<number | null>(null)
const reasoningDuration = ref(0)
watch(
  () => reasoningEntries.value.length,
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
const reasoningStreaming = computed(
  () => props.loading && !props.stopped && reasoningEntries.value.length > 0,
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
  <div v-if="hasContent" class="chat-progress-cards" data-test="chat-progress-cards">
    <!-- 活动胶囊（ZCode 风格完成卡）：状态 + 用时 + 步数 + 摘要；点击展开/收起工作细节 -->
    <ChatRunActivityCapsule
      :activity="activity"
      :expanded="detailsExpanded"
      @toggle="detailsExpanded = !detailsExpanded"
    />

    <div v-show="detailsExpanded" class="chat-progress-cards__details">
      <!-- 总览条：进行中 / 子代理并行数 / 步骤完成度（数据全部来自既有进度事件） -->
      <ChatTaskOverview :entries="effectiveEntries" />

      <!-- 思考行：进行中「思考中」→ 结束后「思考了 N 秒」，默认折叠可展开 -->
      <ChatReasoningBlock
        :entries="reasoningEntries"
        :duration-seconds="reasoningDuration"
        :streaming="reasoningStreaming"
      />

      <!-- 时间线：叙述（记忆/计划汇报）与工具步骤按发生顺序混排；工具只出现一次 -->
      <template v-for="(item, index) in timeline" :key="item.key">
        <ChatNarration
          v-if="item.type === 'narration'"
          :entries="item.entries"
          :show-header="index === 0"
        />
        <ChatTodoCard
          v-else-if="item.type === 'plan'"
          :steps="item.payload.steps || []"
          :status="String(item.payload.status || 'success')"
        />
        <ChatDiskToolCard
          v-else-if="item.type === 'step' && item.payload.disk_card"
          :payload="item.payload"
          @send="(text: string) => emit('send', text)"
        />
        <ChatStepCard
          v-else-if="item.type === 'step'"
          :payload="item.payload"
          :technical="props.technical"
          :show-stop="true"
          :repeat="item.repeat"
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
.chat-progress-cards {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
}
.chat-progress-cards__details {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
}

</style>
