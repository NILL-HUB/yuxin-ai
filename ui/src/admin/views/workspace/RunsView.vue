<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppTag from '@/shared/components/AppTag.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import { listAgents, type AdminAgent } from '@/shared/services/admin-agents'
import { listWorkspaceRuns, type WorkspaceRun } from '@/shared/services/admin-workspace'
import { getErrorMessage } from '@/shared/utils/error'
import { formatAgentTime } from '@/admin/utils/admin-agent-display'

const { t } = useI18n()

const agents = ref<AdminAgent[]>([])
const runs = ref<WorkspaceRun[]>([])
const loading = ref(false)
const error = ref('')
const agentId = ref('')
const trigger = ref('')
const status = ref('')

const agentName = computed(() => {
  const map = new Map(agents.value.map((agent) => [agent.id, agent.name]))
  return (id: string) => map.get(id) || (id ? id.slice(0, 8) : '-')
})

const triggerLabel = (value: string) => {
  const key = `admin.workspace.runs.trigger${value.charAt(0).toUpperCase()}${value.slice(1)}`
  return t(key)
}

const statusLabel = (value: string) => {
  const key = `admin.workspace.runs.status${value.charAt(0).toUpperCase()}${value.slice(1)}`
  return t(key)
}

const statusVariant = (value: string) => {
  if (value === 'success') return 'success'
  if (value === 'failed') return 'danger'
  if (value === 'drafted') return 'warning'
  if (value === 'running') return 'info'
  return 'neutral'
}

const formatDuration = (ms: number) => {
  if (!ms) return '-'
  if (ms < 1000) return `${ms}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

const formatTokens = (tokens: number) => (tokens >= 1000 ? `${(tokens / 1000).toFixed(1)}k` : String(tokens || 0))

const loadAgents = async () => {
  try {
    agents.value = await listAgents()
  } catch {
    agents.value = []
  }
}

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    runs.value = await listWorkspaceRuns({
      agent_id: agentId.value || undefined,
      trigger: trigger.value || undefined,
      status: status.value || undefined,
      limit: 100,
    })
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.common.retry'))
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  await loadAgents()
  await load()
})
</script>

<template>
  <div class="runs-page">
    <div class="runs-head">
      <div>
        <h3>{{ t('admin.workspace.runs.title') }}</h3>
        <p>{{ t('admin.workspace.runs.description') }}</p>
      </div>
      <AppButton variant="outline" size="small" :loading="loading" @click="load">
        {{ t('admin.workspace.common.refresh') }}
      </AppButton>
    </div>

    <div class="runs-filters">
      <select v-model="agentId" class="run-select" @change="load">
        <option value="">{{ t('admin.workspace.runs.allAgents') }}</option>
        <option v-for="agent in agents" :key="agent.id" :value="agent.id">{{ agent.name }}</option>
      </select>
      <select v-model="trigger" class="run-select" @change="load">
        <option value="">{{ t('admin.workspace.runs.triggerAll') }}</option>
        <option value="chat">{{ t('admin.workspace.runs.triggerChat') }}</option>
        <option value="invoke">{{ t('admin.workspace.runs.triggerInvoke') }}</option>
        <option value="schedule">{{ t('admin.workspace.runs.triggerSchedule') }}</option>
      </select>
      <select v-model="status" class="run-select" @change="load">
        <option value="">{{ t('admin.workspace.runs.statusAll') }}</option>
        <option value="success">{{ t('admin.workspace.runs.statusSuccess') }}</option>
        <option value="failed">{{ t('admin.workspace.runs.statusFailed') }}</option>
        <option value="drafted">{{ t('admin.workspace.runs.statusDrafted') }}</option>
        <option value="running">{{ t('admin.workspace.runs.statusRunning') }}</option>
      </select>
    </div>

    <div v-if="error" class="runs-error">
      <span>{{ error }}</span>
      <AppButton variant="text" size="small" @click="load">{{ t('admin.workspace.common.retry') }}</AppButton>
    </div>

    <AppEmpty v-if="!loading && !runs.length" variant="page" :title="t('admin.workspace.runs.empty')" />

    <AppCard v-else variant="surface" padding="none" class="runs-table-card">
      <div class="runs-table">
        <div class="runs-row runs-row--head">
          <span>{{ t('admin.workspace.runs.agent') }}</span>
          <span>{{ t('admin.workspace.runs.trigger') }}</span>
          <span>{{ t('admin.workspace.runs.status') }}</span>
          <span>{{ t('admin.workspace.runs.startedAt') }}</span>
          <span>{{ t('admin.workspace.runs.duration') }}</span>
          <span>{{ t('admin.workspace.runs.tokens') }}</span>
          <span>{{ t('admin.workspace.runs.error') }}</span>
        </div>
        <div v-for="run in runs" :key="run.id" class="runs-row">
          <span class="cell-agent">{{ run.agent_name || agentName(run.agent_id) }}</span>
          <span>{{ triggerLabel(run.trigger) }}</span>
          <span><AppTag :variant="statusVariant(run.status)">{{ statusLabel(run.status) }}</AppTag></span>
          <span class="cell-muted">{{ formatAgentTime(run.started_at) }}</span>
          <span class="cell-muted">{{ formatDuration(run.duration_ms) }}</span>
          <span class="cell-muted">{{ formatTokens(run.tokens) }}</span>
          <span class="cell-error" :title="run.error_message">{{ run.error_message || '-' }}</span>
        </div>
      </div>
    </AppCard>
  </div>
</template>

<style scoped>
.runs-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.runs-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.runs-head h3 {
  margin: 0;
  font-size: 16px;
  color: var(--color-text-1);
}

.runs-head p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--color-text-3);
}

.runs-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.run-select {
  height: 32px;
  min-width: 150px;
  padding: 0 10px;
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-1);
  font-size: 13px;
}

.runs-error {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--color-danger-light-3);
  border-radius: 8px;
  color: var(--color-danger-6);
  background: var(--color-danger-light-1);
}

.runs-table-card {
  overflow: hidden;
}

.runs-table {
  overflow-x: auto;
}

.runs-row {
  display: grid;
  grid-template-columns: minmax(150px, 1.2fr) 110px 110px 170px 90px 80px minmax(200px, 1.6fr);
  gap: 10px;
  align-items: center;
  padding: 10px 14px;
  border-bottom: 1px solid var(--color-border-1);
  font-size: 13px;
  color: var(--color-text-2);
  min-width: 960px;
}

.runs-row--head {
  background: var(--color-fill-1);
  font-size: 12px;
  font-weight: 600;
  color: var(--color-text-3);
}

.runs-row:last-child {
  border-bottom: none;
}

.cell-agent {
  font-weight: 600;
  color: var(--color-text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cell-muted {
  color: var(--color-text-3);
}

.cell-error {
  color: var(--color-danger-6);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
