<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import {
  enableScheduleTask,
  listScheduleTasks,
  runScheduleTaskNow,
  type ScheduleTaskItem,
} from '@/shared/services/schedule-task'
import { getErrorMessage } from '@/shared/utils/error'
import { formatAgentTime } from '@/admin/utils/admin-agent-display'

const { t } = useI18n()

const loading = ref(false)
const error = ref('')
const tasks = ref<ScheduleTaskItem[]>([])
const actionId = ref('')

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    const res = await listScheduleTasks(1, 100, true)
    tasks.value = res.data.items || []
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.common.retry'))
  } finally {
    loading.value = false
  }
}

const toggle = async (task: ScheduleTaskItem) => {
  actionId.value = `${task.id}:toggle`
  try {
    await enableScheduleTask(task.id, !task.enabled, true)
    Message.success(t('admin.workspace.mobile.scheduleUpdated'))
    await load()
  } catch (err) {
    Message.error(getErrorMessage(err, t('admin.workspace.common.retry')))
  } finally {
    actionId.value = ''
  }
}

const runNow = async (task: ScheduleTaskItem) => {
  actionId.value = `${task.id}:run`
  try {
    await runScheduleTaskNow(task.id, true)
    Message.success(t('admin.workspace.mobile.runStarted'))
    await load()
  } catch (err) {
    Message.error(getErrorMessage(err, t('admin.workspace.common.retry')))
  } finally {
    actionId.value = ''
  }
}

onMounted(load)
</script>

<template>
  <div class="ms-page">
    <header class="ms-head">
      <div>
        <h1>{{ t('admin.workspace.nav.schedules') }}</h1>
        <p>{{ t('admin.workspace.capabilities.schedulesHint') }}</p>
      </div>
      <button class="ms-refresh" :disabled="loading" @click="load">{{ t('admin.workspace.common.refresh') }}</button>
    </header>

    <p v-if="error" class="ms-error">{{ error }}</p>
    <p v-if="!loading && !tasks.length" class="ms-empty">{{ t('admin.workspace.mobile.noSchedules') }}</p>

    <article v-for="task in tasks" :key="task.id" class="ms-card">
      <div class="ms-card-head">
        <strong>{{ task.name }}</strong>
        <span class="ms-state" :class="{ 'is-off': !task.enabled }">
          {{ task.enabled ? t('admin.workspace.mobile.enable') : t('admin.workspace.mobile.disable') }}
        </span>
      </div>
      <p class="ms-prompt">{{ task.cron_humanized || task.cron_expression }} · {{ task.prompt }}</p>
      <div class="ms-meta">
        <span>{{ t('admin.workspace.mobile.lastRun') }}：{{ task.last_run_at ? formatAgentTime(task.last_run_at) : t('admin.workspace.mobile.never') }}</span>
        <span>{{ t('admin.workspace.mobile.nextRun') }}：{{ task.next_run_at ? formatAgentTime(task.next_run_at) : '-' }}</span>
      </div>
      <div class="ms-actions">
        <button :disabled="Boolean(actionId)" @click="runNow(task)">
          {{ t('admin.workspace.mobile.runNow') }}
        </button>
        <button :disabled="Boolean(actionId)" @click="toggle(task)">
          {{ task.enabled ? t('admin.workspace.mobile.disable') : t('admin.workspace.mobile.enable') }}
        </button>
      </div>
    </article>
  </div>
</template>

<style scoped>
.ms-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 14px 24px;
}

.ms-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.ms-head h1 {
  margin: 0;
  font-size: 20px;
  color: var(--color-text-1);
}

.ms-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--color-text-3);
}

.ms-refresh {
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 10px;
  font-size: 12px;
}

.ms-error {
  margin: 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--color-danger-light-1);
  color: var(--color-danger-6);
  font-size: 12px;
}

.ms-empty {
  margin: 24px 0;
  text-align: center;
  font-size: 12px;
  color: var(--color-text-3);
}

.ms-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border: 1px solid var(--color-border-2);
  border-radius: 12px;
  background: var(--color-bg-2);
}

.ms-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ms-card-head strong {
  font-size: 14px;
  color: var(--color-text-1);
}

.ms-state {
  font-size: 11px;
  color: var(--color-primary-6);
}

.ms-state.is-off {
  color: var(--color-text-3);
}

.ms-prompt {
  margin: 0;
  font-size: 12px;
  color: var(--color-text-2);
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.ms-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 11px;
  color: var(--color-text-3);
}

.ms-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.ms-actions button {
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 12px;
  font-size: 12px;
}
</style>
