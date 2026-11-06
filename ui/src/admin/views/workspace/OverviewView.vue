<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppTag from '@/shared/components/AppTag.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import {
  getWorkspaceInboxCounts,
  getWorkspaceOverview,
  type WorkspaceOverview,
  type WorkspaceWorkItem,
  listWorkspaceInbox,
} from '@/shared/services/admin-workspace'
import { getErrorMessage } from '@/shared/utils/error'
import { formatAgentTime } from '@/admin/utils/admin-agent-display'

const { t } = useI18n()
const router = useRouter()

const loading = ref(false)
const error = ref('')
const overview = ref<WorkspaceOverview | null>(null)
const pendingItems = ref<WorkspaceWorkItem[]>([])
const pendingCounts = ref<Record<string, number>>({})

const stats = computed(() => {
  const data = overview.value
  if (!data) return []
  return [
    { key: 'agents', label: t('admin.workspace.overview.agentsTotal'), value: data.agents.total, hint: `${t('admin.workspace.overview.agentsEnabled')} ${data.agents.enabled}` },
    { key: 'active', label: t('admin.workspace.overview.agentsActive'), value: data.agents.active_24h, hint: `${t('admin.workspace.overview.runs24h')} ${data.runs.total}` },
    { key: 'inbox', label: t('admin.workspace.overview.pendingInbox'), value: data.inbox.pending, hint: t('admin.workspace.overview.viewInbox'), action: () => router.push('/admin/workspace/inbox') },
    { key: 'failed', label: t('admin.workspace.overview.failedRuns'), value: data.runs.failed, hint: `${t('admin.workspace.overview.avgDuration')} ${formatDuration(data.runs.avg_duration_ms)}` },
  ]
})

const formatDuration = (ms: number) => {
  if (!ms) return '-'
  if (ms < 1000) return `${ms}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

const formatTokens = (tokens: number) => (tokens >= 1000 ? `${(tokens / 1000).toFixed(1)}k` : String(tokens || 0))

const statusVariant = (status: string) => {
  if (status === 'success') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'drafted') return 'warning'
  return 'neutral'
}

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    const [data, counts] = await Promise.all([
      getWorkspaceOverview(),
      getWorkspaceInboxCounts(),
    ])
    overview.value = data
    pendingCounts.value = counts.counts || {}
    pendingItems.value = await listWorkspaceInbox({ status: 'pending', limit: 5 })
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.common.retry'))
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="overview-page">
    <div class="overview-toolbar">
      <div class="overview-chips">
        <AppTag v-for="(count, type) in pendingCounts" :key="type" variant="warning">
          {{ t(`admin.workspace.inbox.type.${type}`) }} {{ count }}
        </AppTag>
      </div>
      <AppButton variant="outline" size="small" :loading="loading" @click="load">
        {{ t('admin.workspace.common.refresh') }}
      </AppButton>
    </div>

    <div v-if="error" class="overview-error">
      <span>{{ error }}</span>
      <AppButton variant="text" size="small" @click="load">{{ t('admin.workspace.common.retry') }}</AppButton>
    </div>

    <div class="stat-grid">
      <AppCard v-for="stat in stats" :key="stat.key" variant="surface" padding="medium" :interactive="Boolean(stat.action)" @click="stat.action?.()">
        <p class="stat-label">{{ stat.label }}</p>
        <p class="stat-value">{{ stat.value }}</p>
        <p class="stat-hint">{{ stat.hint }}</p>
      </AppCard>
    </div>

    <div class="overview-columns">
      <AppCard variant="surface" padding="none" class="panel">
        <template #title>
          <div class="panel-head">
            <span>{{ t('admin.workspace.overview.recentRuns') }}</span>
            <AppButton variant="text" size="small" @click="router.push('/admin/workspace/runs')">
              {{ t('admin.workspace.overview.viewRuns') }}
            </AppButton>
          </div>
        </template>
        <AppEmpty v-if="!overview?.recent_runs?.length" variant="inline" :title="t('admin.workspace.overview.emptyRuns')" />
        <div v-else class="run-list">
          <div v-for="run in overview.recent_runs" :key="run.id" class="run-row">
            <div class="run-main">
              <span class="run-agent">{{ run.agent_name || run.agent_id.slice(0, 8) }}</span>
              <span class="run-trigger">{{ t(`admin.workspace.runs.trigger${run.trigger.charAt(0).toUpperCase()}${run.trigger.slice(1)}`) }}</span>
            </div>
            <div class="run-meta">
              <AppTag :variant="statusVariant(run.status)">
                {{ t(`admin.workspace.runs.status${run.status.charAt(0).toUpperCase()}${run.status.slice(1)}`) }}
              </AppTag>
              <span>{{ formatAgentTime(run.started_at) }}</span>
              <span>{{ formatDuration(run.duration_ms) }}</span>
              <span>{{ formatTokens(run.tokens) }} {{ t('admin.workspace.runs.tokens') }}</span>
            </div>
          </div>
        </div>
      </AppCard>

      <AppCard variant="surface" padding="none" class="panel">
        <template #title>
          <div class="panel-head">
            <span>{{ t('admin.workspace.overview.inboxPreview') }}</span>
            <AppButton variant="text" size="small" @click="router.push('/admin/workspace/inbox')">
              {{ t('admin.workspace.overview.viewInbox') }}
            </AppButton>
          </div>
        </template>
        <AppEmpty v-if="!pendingItems.length" variant="inline" :title="t('admin.workspace.inbox.empty')" />
        <div v-else class="inbox-preview">
          <button v-for="item in pendingItems" :key="item.id" class="inbox-row" @click="router.push('/admin/workspace/inbox')">
            <div class="inbox-main">
              <span class="inbox-title">{{ item.title }}</span>
              <span class="inbox-summary">{{ item.summary }}</span>
            </div>
            <AppTag :variant="item.risk === 'high' ? 'danger' : item.risk === 'low' ? 'success' : 'warning'">
              {{ t(`admin.workspace.inbox.type.${item.type}`) }}
            </AppTag>
          </button>
        </div>
      </AppCard>
    </div>

    <AppCard variant="surface" padding="medium" class="panel">
      <template #title>
        <div class="panel-head">
          <span>{{ t('admin.workspace.overview.scheduleHealth') }}</span>
          <AppButton variant="text" size="small" @click="router.push('/admin/workspace/schedules')">
            {{ t('admin.workspace.common.open') }}
          </AppButton>
        </div>
      </template>
      <div class="schedule-grid">
        <div><span>{{ t('admin.workspace.overview.scheduleTotal') }}</span><strong>{{ overview?.schedules.total ?? 0 }}</strong></div>
        <div><span>{{ t('admin.workspace.overview.scheduleEnabled') }}</span><strong>{{ overview?.schedules.enabled ?? 0 }}</strong></div>
        <div><span>{{ t('admin.workspace.overview.scheduleUpcoming') }}</span><strong>{{ overview?.schedules.upcoming ?? 0 }}</strong></div>
        <div><span>{{ t('admin.workspace.overview.scheduleFailed') }}</span><strong class="danger">{{ overview?.schedules.failed_last_run ?? 0 }}</strong></div>
      </div>
    </AppCard>
  </div>
</template>

<style scoped>
.overview-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.overview-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.overview-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.overview-error {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--color-danger-light-3);
  border-radius: 8px;
  color: var(--color-danger-6);
  background: var(--color-danger-light-1);
}

.stat-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.stat-label {
  margin: 0;
  font-size: 12px;
  color: var(--color-text-3);
}

.stat-value {
  margin: 4px 0 2px;
  font-size: 26px;
  font-weight: 700;
  line-height: 1.15;
  color: var(--color-text-1);
}

.stat-hint {
  margin: 0;
  font-size: 12px;
  color: var(--color-text-3);
}

.overview-columns {
  display: grid;
  grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr);
  gap: 12px;
}

.panel {
  min-width: 0;
}

.panel :deep(.app-card__title) {
  margin: 0;
}

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--color-border-2);
  font-size: 14px;
  font-weight: 600;
}

.run-list,
.inbox-preview {
  display: flex;
  flex-direction: column;
}

.run-row,
.inbox-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--color-border-1);
  background: transparent;
  border-left: none;
  border-right: none;
  border-top: none;
  text-align: left;
  cursor: default;
}

.inbox-row {
  cursor: pointer;
  color: inherit;
}

.inbox-row:hover {
  background: var(--color-fill-1);
}

.run-row:last-child,
.inbox-row:last-child {
  border-bottom: none;
}

.run-main,
.inbox-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.run-agent,
.inbox-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-1);
}

.run-trigger,
.inbox-summary {
  font-size: 12px;
  color: var(--color-text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 420px;
}

.run-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 12px;
  color: var(--color-text-3);
  white-space: nowrap;
}

.schedule-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.schedule-grid div {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--color-fill-1);
}

.schedule-grid span {
  font-size: 12px;
  color: var(--color-text-3);
}

.schedule-grid strong {
  font-size: 20px;
  color: var(--color-text-1);
}

.schedule-grid strong.danger {
  color: var(--color-danger-6);
}

@media (max-width: 1100px) {
  .stat-grid,
  .schedule-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .overview-columns {
    grid-template-columns: 1fr;
  }
}
</style>
