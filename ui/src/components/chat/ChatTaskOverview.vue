<script setup lang="ts">
/**
 * 任务总览条（对话 UI 组件层）。
 *
 * 在所有进度卡之上给一行「跑到哪了」：进行中 / 子代理并行数 / 步骤完成度 /
 * 失败数。数据全部来自既有 `agent_progress` 事件（无新增后端字段依赖），
 * 空进度不渲染。真正的并行执行由后续异步调度器补齐，这里先把可见性做好。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { ProgressEntry } from '@/views/shared/chat-progress'

const props = defineProps<{ entries: ProgressEntry[] }>()

const { t } = useI18n()

const toolEntries = computed(() =>
  props.entries.filter((entry) => ['tool', 'subagent'].includes(String(entry.payload.stage))),
)

const runningTools = computed(
  () => toolEntries.value.filter((entry) => String(entry.payload.status) === 'running').length,
)

const failedTools = computed(
  () => toolEntries.value.filter((entry) => String(entry.payload.status) === 'error').length,
)

const completedTools = computed(
  () => toolEntries.value.filter((entry) => String(entry.payload.status) === 'success').length,
)

const runningAgentCount = computed(() => {
  const ids = new Set<string>()
  props.entries.forEach((entry) => {
    if (
      String(entry.payload.stage) === 'agent' &&
      String(entry.payload.status) === 'running' &&
      entry.payload.agent_id
    ) {
      ids.add(String(entry.payload.agent_id))
    }
  })
  return ids.size
})

const planEntry = computed(() =>
  [...props.entries]
    .reverse()
    .find((entry) => String(entry.payload.stage) === 'plan' && (entry.payload.steps || []).length > 0),
)

const planSteps = computed(() => planEntry.value?.payload.steps || [])

const doneSteps = computed(
  () => planSteps.value.filter((step) => String(step.status) === 'success').length,
)

const totalSteps = computed(() => planSteps.value.length)

/** 只有记忆/思考时没有“任务量”可报，不显示「已处理 0 项」这种机械总览。 */
const hasTaskData = computed(
  () => toolEntries.value.length > 0 || runningAgentCount.value > 0 || totalSteps.value > 0,
)

const isRunning = computed(() => runningTools.value > 0 || runningAgentCount.value > 0)

const parts = computed(() => {
  const output: string[] = []
  if (isRunning.value) {
    output.push(t('chat.progress.overview.running'))
    if (runningTools.value > 0) {
      output.push(t('chat.progress.overview.runningTools', { count: runningTools.value }))
    }
    if (runningAgentCount.value > 0) {
      output.push(t('chat.progress.overview.runningAgents', { count: runningAgentCount.value }))
    }
    if (totalSteps.value > 0) {
      output.push(
        t('chat.progress.overview.stepProgress', {
          done: doneSteps.value,
          total: totalSteps.value,
        }),
      )
    }
  } else if (failedTools.value > 0) {
    output.push(t('chat.progress.overview.finishedWithErrors', { count: failedTools.value }))
  } else {
    output.push(t('chat.progress.overview.finished', { count: completedTools.value }))
  }
  return output
})

const percent = computed(() =>
  totalSteps.value > 0 ? Math.round((doneSteps.value / totalSteps.value) * 100) : 0,
)
</script>

<template>
  <div
    v-if="entries.length > 0 && hasTaskData"
    class="task-overview"
    :class="{ 'task-overview--running': isRunning }"
    data-test="chat-task-overview"
  >
    <span class="task-overview__dot" aria-hidden="true" />
    <span class="task-overview__text">{{ parts.join(' · ') }}</span>
    <span
      v-if="totalSteps > 0"
      class="task-overview__bar"
      role="progressbar"
      :aria-valuenow="percent"
      aria-valuemin="0"
      aria-valuemax="100"
      :aria-label="t('chat.progress.overview.stepProgress', { done: doneSteps, total: totalSteps })"
    >
      <span class="task-overview__bar-fill" :style="{ width: `${percent}%` }" />
    </span>
  </div>
</template>

<style scoped>
.task-overview {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding: 2px 2px 4px;
  color: var(--aicss-muted);
  font-size: 12.5px;
}

.task-overview__dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--aicss-muted);
}

.task-overview--running .task-overview__dot {
  background: var(--aicss-accent);
  animation: task-overview-pulse 1.4s ease infinite;
}

.task-overview__text {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-overview__bar {
  flex: none;
  width: 88px;
  height: 4px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  overflow: hidden;
}

.task-overview__bar-fill {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--aicss-accent);
  transition: width 0.3s ease;
}

@keyframes task-overview-pulse {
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
  .task-overview--running .task-overview__dot {
    animation: none;
  }

  .task-overview__bar-fill {
    transition: none;
  }
}
</style>
