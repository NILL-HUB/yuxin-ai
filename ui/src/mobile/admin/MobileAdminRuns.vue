<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { listAgents, type AdminAgent } from '@/shared/services/admin-agents'
import { listWorkspaceRuns, type WorkspaceRun } from '@/shared/services/admin-workspace'
import { getErrorMessage } from '@/shared/utils/error'
import { formatAgentTime } from '@/admin/utils/admin-agent-display'

const { t } = useI18n()

const agents = ref<AdminAgent[]>([])
const runs = ref<WorkspaceRun[]>([])
const loading = ref(false)
const error = ref('')

const agentName = computed(() => {
  const map = new Map(agents.value.map((agent) => [agent.id, agent.name]))
  return (id: string) => map.get(id) || (id ? id.slice(0, 8) : '-')
})

const statusLabel = (value: string) => {
  const key = `admin.workspace.runs.status${value.charAt(0).toUpperCase()}${value.slice(1)}`
  return t(key)
}

const statusClass = (value: string) => `is-${value}`

const formatDuration = (ms: number) => {
  if (!ms) return '-'
  if (ms < 1000) return `${ms}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    const [agentRows, runRows] = await Promise.all([
      listAgents().catch(() => []),
      listWorkspaceRuns({ limit: 100 }),
    ])
    agents.value = agentRows
    runs.value = runRows
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.common.retry'))
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="mr-page">
    <header class="mr-head">
      <div>
        <h1>{{ t('admin.workspace.runs.title') }}</h1>
        <p>{{ t('admin.workspace.runs.description') }}</p>
      </div>
      <button class="mr-refresh" :disabled="loading" @click="load">{{ t('admin.workspace.common.refresh') }}</button>
    </header>

    <p v-if="error" class="mr-error">{{ error }}</p>
    <p v-if="!loading && !runs.length" class="mr-empty">{{ t('admin.workspace.runs.empty') }}</p>

    <article v-for="run in runs" :key="run.id" class="mr-card">
      <div class="mr-card-head">
        <strong>{{ run.agent_name || agentName(run.agent_id) }}</strong>
        <span class="mr-status" :class="statusClass(run.status)">{{ statusLabel(run.status) }}</span>
      </div>
      <div class="mr-meta">
        <span>{{ t(`admin.workspace.runs.trigger${run.trigger.charAt(0).toUpperCase()}${run.trigger.slice(1)}`) }}</span>
        <span>{{ formatAgentTime(run.started_at) }}</span>
        <span>{{ formatDuration(run.duration_ms) }}</span>
        <span>{{ run.tokens }} {{ t('admin.workspace.runs.tokens') }}</span>
      </div>
      <p v-if="run.error_message" class="mr-error-text">{{ run.error_message }}</p>
    </article>
  </div>
</template>

<style scoped>
.mr-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 14px 24px;
}

.mr-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.mr-head h1 {
  margin: 0;
  font-size: 20px;
  color: var(--color-text-1);
}

.mr-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--color-text-3);
}

.mr-refresh {
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 10px;
  font-size: 12px;
}

.mr-error {
  margin: 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
  font-size: 12px;
}

.mr-empty {
  margin: 24px 0;
  text-align: center;
  font-size: 12px;
  color: var(--color-text-3);
}

.mr-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border: 1px solid var(--color-border-2);
  border-radius: 12px;
  background: var(--color-bg-2);
}

.mr-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.mr-card-head strong {
  min-width: 0;
  font-size: 14px;
  color: var(--color-text-1);
  overflow-wrap: anywhere;
}

.mr-status {
  font-size: 11px;
  color: var(--color-text-3);
}

.mr-status.is-success {
  color: var(--aicss-success, var(--aicss-accent));
}

.mr-status.is-failed {
  color: var(--aicss-danger);
}

.mr-status.is-drafted {
  color: var(--aicss-warning);
}

.mr-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 11px;
  color: var(--color-text-3);
}

.mr-error-text {
  margin: 0;
  font-size: 11px;
  color: var(--aicss-danger);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
