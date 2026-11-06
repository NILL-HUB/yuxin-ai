<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getWorkspaceInboxCounts, getWorkspaceOverview, listWorkspaceInbox, type WorkspaceOverview, type WorkspaceWorkItem } from '@/shared/services/admin-workspace'
import { getErrorMessage } from '@/shared/utils/error'
import { formatAgentTime } from '@/admin/utils/admin-agent-display'

const { t } = useI18n()
const router = useRouter()

const loading = ref(false)
const error = ref('')
const overview = ref<WorkspaceOverview | null>(null)
const counts = ref<Record<string, number>>({})
const items = ref<WorkspaceWorkItem[]>([])

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    const [data, inboxCounts, pending] = await Promise.all([
      getWorkspaceOverview(),
      getWorkspaceInboxCounts(),
      listWorkspaceInbox({ status: 'pending', limit: 3 }),
    ])
    overview.value = data
    counts.value = inboxCounts.counts || {}
    items.value = pending
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.common.retry'))
  } finally {
    loading.value = false
  }
}

const statusLabel = (value: string) => {
  const key = `admin.workspace.runs.status${value.charAt(0).toUpperCase()}${value.slice(1)}`
  return t(key)
}

onMounted(load)
</script>

<template>
  <div class="ma-page">
    <header class="ma-head">
      <div>
        <h1>{{ t('admin.workspace.mobile.title') }}</h1>
      </div>
      <button class="ma-refresh" :disabled="loading" @click="load">{{ t('admin.workspace.common.refresh') }}</button>
    </header>

    <p v-if="error" class="ma-error">{{ error }}</p>

    <section class="ma-stat-grid">
      <button class="ma-stat" @click="router.push('/admin/m/inbox')">
        <span>{{ t('admin.workspace.overview.pendingInbox') }}</span>
        <strong>{{ overview?.inbox.pending ?? 0 }}</strong>
      </button>
      <button class="ma-stat" @click="router.push('/admin/m/chat')">
        <span>{{ t('admin.workspace.overview.agentsEnabled') }}</span>
        <strong>{{ overview?.agents.enabled ?? 0 }}</strong>
      </button>
      <button class="ma-stat" @click="router.push('/admin/m/schedules')">
        <span>{{ t('admin.workspace.overview.scheduleUpcoming') }}</span>
        <strong>{{ overview?.schedules.upcoming ?? 0 }}</strong>
      </button>
      <div class="ma-stat">
        <span>{{ t('admin.workspace.overview.failedRuns') }}</span>
        <strong class="danger">{{ overview?.runs.failed ?? 0 }}</strong>
      </div>
    </section>

    <section class="ma-panel">
      <div class="ma-panel-head">
        <span>{{ t('admin.workspace.overview.inboxPreview') }}</span>
        <button @click="router.push('/admin/m/inbox')">{{ t('admin.workspace.overview.viewInbox') }}</button>
      </div>
      <p v-if="!items.length" class="ma-empty">{{ t('admin.workspace.inbox.empty') }}</p>
      <button v-for="item in items" :key="item.id" class="ma-inbox-row" @click="router.push('/admin/m/inbox')">
        <span class="ma-inbox-title">{{ item.title }}</span>
        <span class="ma-inbox-meta">{{ t(`admin.workspace.inbox.type.${item.type}`) }} · {{ formatAgentTime(item.created_at) }}</span>
      </button>
    </section>

    <section class="ma-panel">
      <div class="ma-panel-head">
        <span>{{ t('admin.workspace.overview.recentRuns') }}</span>
        <button @click="router.push('/admin/workspace/runs')">{{ t('admin.workspace.overview.viewRuns') }}</button>
      </div>
      <p v-if="!overview?.recent_runs?.length" class="ma-empty">{{ t('admin.workspace.overview.emptyRuns') }}</p>
      <div v-for="run in overview?.recent_runs || []" :key="run.id" class="ma-run-row">
        <span>{{ run.agent_name || run.agent_id.slice(0, 8) }}</span>
        <span class="ma-run-meta">{{ statusLabel(run.status) }} · {{ formatAgentTime(run.started_at) }}</span>
      </div>
    </section>
  </div>
</template>

<style scoped>
.ma-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px 14px 24px;
}

.ma-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px;
}

.ma-head h1 {
  margin: 2px 0 0;
  font-size: 20px;
  color: var(--color-text-1);
}

.ma-refresh {
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 10px;
  font-size: 12px;
}

.ma-error {
  margin: 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--color-danger-light-1);
  color: var(--color-danger-6);
  font-size: 12px;
}

.ma-stat-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.ma-stat {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  padding: 12px;
  border: 1px solid var(--color-border-2);
  border-radius: 12px;
  background: var(--color-bg-2);
  text-align: left;
  color: inherit;
}

.ma-stat span {
  font-size: 12px;
  color: var(--color-text-3);
}

.ma-stat strong {
  font-size: 24px;
  color: var(--color-text-1);
}

.ma-stat strong.danger {
  color: var(--color-danger-6);
}

.ma-panel {
  border: 1px solid var(--color-border-2);
  border-radius: 12px;
  background: var(--color-bg-2);
  overflow: hidden;
}

.ma-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px;
  border-bottom: 1px solid var(--color-border-1);
  font-size: 13px;
  font-weight: 600;
}

.ma-panel-head button {
  border: none;
  background: transparent;
  color: var(--color-primary-6);
  font-size: 12px;
}

.ma-empty {
  margin: 0;
  padding: 18px 12px;
  text-align: center;
  font-size: 12px;
  color: var(--color-text-3);
}

.ma-inbox-row,
.ma-run-row {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 10px 12px;
  border: none;
  border-bottom: 1px solid var(--color-border-1);
  background: transparent;
  text-align: left;
  color: inherit;
}

.ma-inbox-row:last-child,
.ma-run-row:last-child {
  border-bottom: none;
}

.ma-inbox-title,
.ma-run-row > span:first-child {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-1);
}

.ma-inbox-meta,
.ma-run-meta {
  font-size: 11px;
  color: var(--color-text-3);
}
</style>
