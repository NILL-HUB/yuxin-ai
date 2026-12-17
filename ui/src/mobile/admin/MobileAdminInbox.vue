<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { listWorkspaceInbox, resolveWorkspaceItem, type WorkspaceWorkItem } from '@/shared/services/admin-workspace'
import { getErrorMessage } from '@/shared/utils/error'
import { formatAgentTime } from '@/admin/utils/admin-agent-display'
import { useAdminStore } from '@/shared/stores/admin'

const { t } = useI18n()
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

const loading = ref(false)
const error = ref('')
const items = ref<WorkspaceWorkItem[]>([])
const actionId = ref('')
const activeType = ref('')

const filters = [
  { value: '', label: 'admin.workspace.common.all' },
  { value: 'agent_draft', label: 'admin.workspace.inbox.type.agent_draft' },
  { value: 'failed_run', label: 'admin.workspace.inbox.type.failed_run' },
  { value: 'agent_proposal', label: 'admin.workspace.inbox.type.agent_proposal' },
  { value: 'tool_proposal', label: 'admin.workspace.inbox.type.tool_proposal' },
  { value: 'workflow_version', label: 'admin.workspace.inbox.type.workflow_version' },
]

const visibleItems = computed(() =>
  activeType.value ? items.value.filter((item) => item.type === activeType.value) : items.value,
)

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

const confirm = (item: WorkspaceWorkItem, action: 'approve' | 'reject' | 'dismiss') =>
  new Promise<boolean>((resolve) => {
    const titleKey =
      action === 'approve'
        ? 'admin.workspace.inbox.approveConfirm'
        : action === 'reject'
          ? 'admin.workspace.inbox.rejectConfirm'
          : 'admin.workspace.inbox.dismissConfirm'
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
      onOk: () => resolve(true),
      onCancel: () => resolve(false),
    })
  })

const resolve = async (item: WorkspaceWorkItem, action: 'approve' | 'reject' | 'dismiss') => {
  if (!(await confirm(item, action))) return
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
  <div class="ma-page">
    <header class="ma-head">
      <div>
        <h1>{{ t('admin.workspace.inbox.title') }}</h1>
        <p>{{ t('admin.workspace.inbox.description') }}</p>
      </div>
      <button class="ma-refresh" :disabled="loading" @click="load">{{ t('admin.workspace.common.refresh') }}</button>
    </header>

    <div class="ma-filters">
      <button
        v-for="filter in filters"
        :key="filter.value"
        class="ma-chip"
        :class="{ 'is-on': activeType === filter.value }"
        @click="activeType = filter.value"
      >
        {{ t(filter.label) }}
      </button>
    </div>

    <p v-if="error" class="ma-error">{{ error }}</p>
    <p v-if="!loading && !visibleItems.length" class="ma-empty">{{ t('admin.workspace.inbox.empty') }}</p>

    <article v-for="item in visibleItems" :key="`${item.type}:${item.id}`" class="ma-card">
      <div class="ma-card-head">
        <span class="ma-type">{{ t(`admin.workspace.inbox.type.${item.type}`) }}</span>
        <span class="ma-time">{{ formatAgentTime(item.created_at) }}</span>
      </div>
      <h2>{{ item.title }}</h2>
      <p v-if="item.summary" class="ma-summary">{{ item.summary }}</p>
      <div class="ma-actions">
        <template v-if="canResolve(item)">
          <button
            v-if="item.type === 'failed_run'"
            class="ma-btn"
            :disabled="actionId === `${item.id}:dismiss`"
            @click="resolve(item, 'dismiss')"
          >
            {{ t('admin.workspace.inbox.dismiss') }}
          </button>
          <button
            v-if="item.type !== 'failed_run'"
            class="ma-btn"
            :disabled="actionId === `${item.id}:reject`"
            @click="resolve(item, 'reject')"
          >
            {{ t('admin.workspace.inbox.reject') }}
          </button>
          <!-- 失败运行不是待审批提案：「批准」语义不适用（此前会弹出
               「批准后会立即执行或发布」，容易让管理员误以为会重跑）。
               此类条目只保留「标记已处理」（2026-11-24 I-033）。 -->
          <button
            v-if="item.type !== 'failed_run'"
            class="ma-btn ma-btn--primary"
            :disabled="actionId === `${item.id}:approve`"
            @click="resolve(item, 'approve')"
          >
            {{ t('admin.workspace.inbox.approve') }}
          </button>
        </template>
        <span v-else class="ma-no-permission">{{ t('admin.workspace.inbox.noPermission') }}</span>
      </div>
    </article>
  </div>
</template>

<style scoped>
.ma-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 14px 24px;
}

.ma-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.ma-head h1 {
  margin: 0;
  font-size: 20px;
  color: var(--color-text-1);
}

.ma-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--color-text-3);
}

.ma-refresh {
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 10px;
  font-size: 12px;
}

.ma-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.ma-chip {
  flex: 0 0 auto;
  border: 1px solid var(--color-border-2);
  border-radius: 999px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 5px 10px;
  font-size: 12px;
}

.ma-chip.is-on {
  border-color: var(--aicss-accent);
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent);
  font-weight: 600;
}

.ma-error {
  margin: 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
  font-size: 12px;
}

.ma-empty {
  margin: 24px 0;
  text-align: center;
  font-size: 12px;
  color: var(--color-text-3);
}

.ma-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border: 1px solid var(--color-border-2);
  border-radius: 12px;
  background: var(--color-bg-2);
}

.ma-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ma-type {
  font-size: 11px;
  color: var(--aicss-accent);
  font-weight: 600;
}

.ma-time {
  font-size: 11px;
  color: var(--color-text-3);
}

.ma-card h2 {
  margin: 0;
  font-size: 14px;
  color: var(--color-text-1);
  overflow-wrap: anywhere;
}

.ma-summary {
  margin: 0;
  font-size: 12px;
  line-height: 1.55;
  color: var(--color-text-2);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.ma-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}

.ma-btn {
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 12px;
  font-size: 12px;
}

.ma-btn--primary {
  border-color: var(--aicss-accent);
  background: var(--aicss-accent);
  color: #fff;
}

.ma-no-permission {
  font-size: 11px;
  color: var(--color-text-3);
}
</style>
