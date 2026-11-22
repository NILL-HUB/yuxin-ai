<script setup lang="ts">
/**
 * 输入框上方的任务胶囊（ZCode 式）：把「主任务/终端」折叠成两个可点胶囊。
 *
 * 为什么：任务坞面板在右上角，用户输入时看不到「现在有没有任务在跑」；
 * ZCode 的做法是在输入框上方放窄胶囊（任务 N / 终端 N），点击展开面板。
 * 数据由页面级 `useRunningTasks` 提供（与面板共用一份轮询，不重复请求）。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { RunningTaskItem } from '@/shared/services/running-tasks'
import { RUNNING_TASK_ACTIVE_STATUSES } from '@/shared/hooks/use-running-tasks'

const props = withDefaults(
  defineProps<{
    items: RunningTaskItem[]
    /** 面板是否已展开（展开时胶囊高亮） */
    expanded?: boolean
  }>(),
  { expanded: false },
)

const emit = defineEmits<{ (e: 'toggle'): void }>()

const { t } = useI18n()

const isActive = (item: RunningTaskItem) =>
  (RUNNING_TASK_ACTIVE_STATUSES as readonly string[]).includes(item.status)

/** 主任务/子代理（chat_run + subtask） */
const taskCount = computed(
  () => props.items.filter((item) => item.kind !== 'terminal' && isActive(item)).length,
)
/** 终端/后台命令 */
const terminalCount = computed(
  () => props.items.filter((item) => item.kind === 'terminal' && isActive(item)).length,
)
// 有任务记录就显示（含已结束的：用户需要回看结果/继续），运行中数量为 0 时置灰
const hasAny = computed(() => props.items.length > 0)
const totalTaskCount = computed(
  () => props.items.filter((item) => item.kind !== 'terminal').length,
)
const totalTerminalCount = computed(
  () => props.items.filter((item) => item.kind === 'terminal').length,
)
const taskIdle = computed(() => taskCount.value === 0)
const hasWaiting = computed(() =>
  props.items.some((item) => item.status === 'waiting_person'),
)
const hasStalled = computed(() =>
  props.items.some((item) => item.status === 'stalled'),
)
</script>

<template>
  <div v-if="hasAny" class="task-chips" data-test="task-dock-chips">
    <button
      type="button"
      class="task-chips__chip"
      :class="{ 'task-chips__chip--expanded': expanded }"
      data-test="task-dock-chip-tasks"
      @click="emit('toggle')"
    >
      <span
        class="task-chips__dot"
        :class="{
          'task-chips__dot--active': !taskIdle,
          'task-chips__dot--waiting': hasWaiting,
          'task-chips__dot--stalled': hasStalled && !hasWaiting,
        }"
      />
      <span class="task-chips__label">{{ t('taskDock.chips.tasks') }}</span>
      <span class="task-chips__count" :class="{ 'task-chips__count--idle': taskIdle }">
        {{ taskCount }}<template v-if="totalTaskCount > taskCount">/{{ totalTaskCount }}</template>
      </span>
    </button>
    <button
      v-if="terminalCount > 0"
      type="button"
      class="task-chips__chip"
      :class="{ 'task-chips__chip--expanded': expanded }"
      data-test="task-dock-chip-terminal"
      @click="emit('toggle')"
    >
      <span class="task-chips__dot task-chips__dot--terminal" />
      <span class="task-chips__label">{{ t('taskDock.chips.terminal') }}</span>
      <span class="task-chips__count" :class="{ 'task-chips__count--idle': terminalCount === 0 }">
        {{ terminalCount }}<template v-if="totalTerminalCount > terminalCount">/{{ totalTerminalCount }}</template>
      </span>
    </button>
  </div>
</template>

<style scoped>
.task-chips {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 0 2px 6px;
  flex-wrap: wrap;
}

.task-chips__chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 24px;
  padding: 0 9px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  color: var(--aicss-text);
  font-size: 12px;
  line-height: 1;
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease;
}

.task-chips__chip:hover,
.task-chips__chip--expanded {
  background: var(--aicss-surface-2);
  border-color: var(--aicss-border-strong);
}

.task-chips__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--aicss-muted);
}

.task-chips__count--idle {
  color: var(--aicss-muted);
  font-weight: 400;
}

.task-chips__dot--active {
  background: var(--aicss-accent);
  animation: task-chips-pulse 1.4s ease infinite;
}

.task-chips__dot--terminal {
  background: var(--aicss-muted);
  animation: none;
}

.task-chips__dot--waiting {
  background: var(--aicss-warning);
}

.task-chips__dot--stalled {
  background: var(--aicss-warning);
}

.task-chips__label {
  color: var(--aicss-muted);
}

.task-chips__count {
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}

@keyframes task-chips-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.35;
  }
}
</style>
