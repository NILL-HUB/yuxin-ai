<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { Message, Modal } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppTag from '@/shared/components/AppTag.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import {
  listWorkspaceInbox,
  resolveWorkspaceItem,
  type WorkspaceWorkItem,
} from '@/shared/services/admin-workspace'
import { getErrorMessage } from '@/shared/utils/error'
import { formatAgentTime } from '@/admin/utils/admin-agent-display'
import { useAdminStore } from '@/shared/stores/admin'

const { t } = useI18n()
const route = useRoute()
const adminStore = useAdminStore()

const RESOLVE_PERMISSION: Record<string, string> = {
  agent_draft: 'agent_pool:manage',
  failed_run: 'agent_pool:manage',
  agent_proposal: 'app:update',
  tool_proposal: 'tool_governance:manage',
  workflow_version: 'workflow:update',
}

const canResolve = (item: WorkspaceWorkItem) =>
  adminStore.hasPermission(RESOLVE_PERMISSION[item.type] || '')

const filters = [
  { value: '', label: 'admin.workspace.common.all' },
  { value: 'agent_draft', label: 'admin.workspace.inbox.type.agent_draft' },
  { value: 'failed_run', label: 'admin.workspace.inbox.type.failed_run' },
  { value: 'agent_proposal', label: 'admin.workspace.inbox.type.agent_proposal' },
  { value: 'tool_proposal', label: 'admin.workspace.inbox.type.tool_proposal' },
  { value: 'workflow_version', label: 'admin.workspace.inbox.type.workflow_version' },
]

const activeType = ref(String(route.query.type || ''))
const loading = ref(false)
const error = ref('')
const items = ref<WorkspaceWorkItem[]>([])
const actionId = ref('')

const visibleItems = computed(() =>
  activeType.value ? items.value.filter((item) => item.type === activeType.value) : items.value,
)

const riskVariant = (risk: string) => {
  if (risk === 'high') return 'danger'
  if (risk === 'low') return 'success'
  return 'warning'
}

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    items.value = await listWorkspaceInbox({ status: 'pending', limit: 200 })
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.common.retry'))
  } finally {
    loading.value = false
  }
}

const canDismiss = (item: WorkspaceWorkItem) => item.type === 'failed_run'

const resolve = async (item: WorkspaceWorkItem, action: 'approve' | 'reject' | 'dismiss') => {
  const titleKey =
    action === 'approve'
      ? 'admin.workspace.inbox.approveConfirm'
      : action === 'reject'
        ? 'admin.workspace.inbox.rejectConfirm'
        : 'admin.workspace.inbox.dismissConfirm'
  const confirmed = await new Promise<boolean>((resolveConfirm) => {
    Modal.confirm({
      title: t(titleKey, { title: item.title }),
      content: item.summary,
      okText: t(
        action === 'approve'
          ? 'admin.workspace.inbox.approve'
          : action === 'reject'
            ? 'admin.workspace.inbox.reject'
            : 'admin.workspace.inbox.dismiss',
      ),
      cancelText: t('admin.workspace.common.cancel'),
      onOk: () => resolveConfirm(true),
      onCancel: () => resolveConfirm(false),
    })
  })
  if (!confirmed) return

  actionId.value = `${item.id}:${action}`
  try {
    await resolveWorkspaceItem({ type: item.type, id: item.id, action })
    Message.success(
      t(
        action === 'approve'
          ? 'admin.workspace.inbox.approved'
          : action === 'reject'
            ? 'admin.workspace.inbox.rejected'
            : 'admin.workspace.inbox.dismissed',
      ),
    )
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
  <div class="inbox-page">
    <div class="inbox-head">
      <div>
        <h3>{{ t('admin.workspace.inbox.title') }}</h3>
        <p>{{ t('admin.workspace.inbox.description') }}</p>
      </div>
      <AppButton variant="outline" size="small" :loading="loading" @click="load">
        {{ t('admin.workspace.common.refresh') }}
      </AppButton>
    </div>

    <div class="inbox-filters">
      <button
        v-for="filter in filters"
        :key="filter.value"
        class="filter-chip"
        :class="{ 'filter-chip--active': activeType === filter.value }"
        @click="activeType = filter.value"
      >
        {{ t(filter.label) }}
      </button>
    </div>

    <div v-if="error" class="inbox-error">
      <span>{{ error }}</span>
      <AppButton variant="text" size="small" @click="load">{{ t('admin.workspace.common.retry') }}</AppButton>
    </div>

    <AppEmpty v-if="!loading && !visibleItems.length" variant="page" :title="t('admin.workspace.inbox.empty')" />

    <div v-else class="inbox-list">
      <AppCard v-for="item in visibleItems" :key="`${item.type}:${item.id}`" variant="surface" padding="medium" class="inbox-card">
        <div class="inbox-card-head">
          <div class="inbox-card-title">
            <AppTag :variant="riskVariant(item.risk)">{{ t(`admin.workspace.inbox.risk.${item.risk}`) }}</AppTag>
            <span>{{ item.title }}</span>
            <AppTag variant="neutral">{{ t(`admin.workspace.inbox.type.${item.type}`) }}</AppTag>
            <AppTag v-if="item.is_live" variant="info">{{ t('admin.workspace.inbox.live') }}</AppTag>
          </div>
          <span class="inbox-time">{{ formatAgentTime(item.created_at) }}</span>
        </div>
        <p v-if="item.summary" class="inbox-card-summary">{{ item.summary }}</p>
        <div class="inbox-card-actions">
          <template v-if="canResolve(item)">
            <AppButton
              v-if="canDismiss(item)"
              variant="text"
              size="small"
              :loading="actionId === `${item.id}:dismiss`"
              @click="resolve(item, 'dismiss')"
            >
              {{ t('admin.workspace.inbox.dismiss') }}
            </AppButton>
            <AppButton
              v-if="item.type !== 'failed_run'"
              variant="outline"
              size="small"
              :loading="actionId === `${item.id}:reject`"
              @click="resolve(item, 'reject')"
            >
              {{ t('admin.workspace.inbox.reject') }}
            </AppButton>
            <AppButton
              variant="primary"
              size="small"
              :loading="actionId === `${item.id}:approve`"
              @click="resolve(item, 'approve')"
            >
              {{ t('admin.workspace.inbox.approve') }}
            </AppButton>
          </template>
          <AppTag v-else variant="neutral">{{ t('admin.workspace.inbox.noPermission') }}</AppTag>
        </div>
      </AppCard>
    </div>
  </div>
</template>

<style scoped>
.inbox-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.inbox-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.inbox-head h3 {
  margin: 0;
  font-size: 16px;
  color: var(--color-text-1);
}

.inbox-head p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--color-text-3);
}

.inbox-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.filter-chip {
  padding: 5px 10px;
  border: 1px solid var(--color-border-2);
  border-radius: 999px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  font-size: 12px;
  cursor: pointer;
}

.filter-chip:hover {
  border-color: var(--color-border-3);
  color: var(--color-text-1);
}

.filter-chip--active {
  border-color: var(--color-primary-light-4);
  background: var(--color-primary-light-1);
  color: var(--color-primary-6);
  font-weight: 600;
}

.inbox-error {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--color-danger-light-3);
  border-radius: 8px;
  color: var(--color-danger-6);
  background: var(--color-danger-light-1);
}

.inbox-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.inbox-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.inbox-card-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 14px;
  font-weight: 600;
  color: var(--color-text-1);
}

.inbox-time {
  font-size: 12px;
  color: var(--color-text-3);
  white-space: nowrap;
}

.inbox-card-summary {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--color-text-2);
  white-space: pre-wrap;
}

.inbox-card-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
