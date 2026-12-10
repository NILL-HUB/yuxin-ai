<script setup lang="ts">
/**
 * 会员工作机与工作区（/admin/agent-hosts，P1 2026-12-10）。
 *
 * 管理面只做运维闭环，不在这里开工作区：
 * - 登记工作机（地址 + token + 容量）→ 探活 → 看到「健康/离线/排空」与容量水位；
 * - 看会员工作区分布 → 强制休眠（保留卷）或销毁（默认**也保留卷**）。
 *
 * 为什么「销毁」默认不删卷：卷里是用户跨天任务的文件，误删无法恢复。
 * 勾选「同时删除磁盘卷」才真正清空，且有二次确认。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'

import AdminPageHero from '@/admin/components/AdminPageHero.vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppModal from '@/shared/components/AppModal.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { usePagination } from '@/shared/hooks/use-pagination'
import { formatNaiveUtcIso } from '@/shared/utils/time-formatter'
import { getErrorMessage } from '@/shared/utils/error'
import {
  createAgentHost,
  deleteAgentHost,
  destroyAgentWorkspace,
  listAgentHosts,
  listAgentWorkspaces,
  probeAgentHost,
  probeAllAgentHosts,
  stopAgentWorkspace,
  updateAgentHost,
  type AgentHostItem,
  type AgentHostStats,
  type AgentWorkspaceItem,
} from '@/admin/services/admin-agent-host'

type TabKey = 'hosts' | 'workspaces'

const { t } = useI18n()
const activeTab = ref<TabKey>('hosts')

const tabs = computed(() => [
  { key: 'hosts' as const, label: t('admin.agentHosts.tabs.hosts') },
  { key: 'workspaces' as const, label: t('admin.agentHosts.tabs.workspaces') },
])

// ---------------------------------------------------------------------------
// 工作机
// ---------------------------------------------------------------------------
const hostsLoading = ref(true)
const probing = ref(false)
const hosts = ref<AgentHostItem[]>([])
const stats = ref<AgentHostStats | null>(null)

const createOpen = ref(false)
const createForm = reactive({
  name: '',
  endpoint: '',
  region: '',
  auth_token: '',
  max_containers: 12,
})

const statusVariant = (status: AgentHostItem['status']) => {
  if (status === 'healthy') return 'success' as const
  if (status === 'draining') return 'warning' as const
  return 'danger' as const
}
const statusLabel = (status: AgentHostItem['status']) =>
  t(`admin.agentHosts.hostStatus.${status}`)

async function loadHosts() {
  hostsLoading.value = true
  try {
    const resp = await listAgentHosts()
    hosts.value = resp.data?.items || []
    stats.value = resp.data?.stats || null
  } catch (error) {
    Message.error(getErrorMessage(error))
  } finally {
    hostsLoading.value = false
  }
}

async function submitCreate() {
  if (!createForm.endpoint.trim() || !createForm.auth_token.trim()) {
    Message.warning(t('admin.agentHosts.create.required'))
    return
  }
  try {
    await createAgentHost({
      name: createForm.name.trim(),
      endpoint: createForm.endpoint.trim(),
      region: createForm.region.trim(),
      auth_token: createForm.auth_token.trim(),
      max_containers: createForm.max_containers,
    })
    Message.success(t('admin.agentHosts.create.done'))
    createOpen.value = false
    createForm.name = ''
    createForm.endpoint = ''
    createForm.region = ''
    createForm.auth_token = ''
    createForm.max_containers = 12
    await loadHosts()
  } catch (error) {
    Message.error(getErrorMessage(error))
  }
}

async function probeOne(host: AgentHostItem) {
  try {
    const result = (await probeAgentHost(host.id)).data || {}
    if (result.ok === false) {
      Message.warning(t('admin.agentHosts.probe.failed', { reason: result.error }))
    } else if (result.runtime_degraded) {
      Message.warning(
        t('admin.agentHosts.probe.degraded', { reason: result.runtime_warning }),
      )
    } else {
      Message.success(t('admin.agentHosts.probe.ok'))
    }
    await loadHosts()
  } catch (error) {
    Message.error(getErrorMessage(error))
  }
}

async function probeAll() {
  probing.value = true
  try {
    const result = (await probeAllAgentHosts()).data || {}
    Message.success(
      t('admin.agentHosts.probe.allDone', {
        healthy: result.healthy ?? 0,
        offline: result.offline ?? 0,
      }),
    )
    await loadHosts()
  } catch (error) {
    Message.error(getErrorMessage(error))
  } finally {
    probing.value = false
  }
}

async function toggleEnabled(host: AgentHostItem) {
  try {
    await updateAgentHost(host.id, { enabled: !host.enabled })
    await loadHosts()
  } catch (error) {
    Message.error(getErrorMessage(error))
  }
}

async function setDraining(host: AgentHostItem) {
  try {
    await updateAgentHost(host.id, {
      status: host.status === 'draining' ? 'healthy' : 'draining',
    })
    await loadHosts()
  } catch (error) {
    Message.error(getErrorMessage(error))
  }
}

const pendingDelete = ref<AgentHostItem | null>(null)

async function confirmDeleteHost() {
  const host = pendingDelete.value
  if (!host) return
  try {
    await deleteAgentHost(host.id)
    Message.success(t('admin.agentHosts.delete.done'))
    await loadHosts()
  } catch (error) {
    Message.error(getErrorMessage(error))
  } finally {
    pendingDelete.value = null
  }
}

// ---------------------------------------------------------------------------
// 工作区
// ---------------------------------------------------------------------------
const workspaces = ref<AgentWorkspaceItem[]>([])
const workspacesLoading = ref(false)
const workspaceStatus = ref('')
const keyword = ref('')
const page = ref(1)
const pageSize = ref(20)
const total = ref(0)
const { onPageChange, onPageSizeChange, resetPage } = usePagination({
  page,
  pageSize,
  total,
  reload: () => loadWorkspaces(),
})

const workspaceStatusOptions = computed(() => [
  { value: '', label: t('admin.agentHosts.workspaceStatus.all') },
  { value: 'running', label: t('admin.agentHosts.workspaceStatus.running') },
  { value: 'stopped', label: t('admin.agentHosts.workspaceStatus.stopped') },
  { value: 'provisioning', label: t('admin.agentHosts.workspaceStatus.provisioning') },
  { value: 'error', label: t('admin.agentHosts.workspaceStatus.error') },
  { value: 'destroyed', label: t('admin.agentHosts.workspaceStatus.destroyed') },
])

const workspaceStatusVariant = (status: AgentWorkspaceItem['status']) => {
  if (status === 'running') return 'success' as const
  if (status === 'stopped') return 'neutral' as const
  if (status === 'provisioning') return 'info' as const
  if (status === 'destroyed') return 'neutral' as const
  return 'danger' as const
}

async function loadWorkspaces() {
  workspacesLoading.value = true
  try {
    const resp = await listAgentWorkspaces({
      current_page: page.value,
      page_size: pageSize.value,
      status: workspaceStatus.value,
      keyword: keyword.value.trim(),
    })
    workspaces.value = resp.data?.list || []
    total.value = resp.data?.pagination?.total ?? 0
  } catch (error) {
    Message.error(getErrorMessage(error))
  } finally {
    workspacesLoading.value = false
  }
}

function applyWorkspaceFilters() {
  resetPage()
  loadWorkspaces()
}

async function stopWorkspace(row: AgentWorkspaceItem) {
  try {
    await stopAgentWorkspace(row.id)
    Message.success(t('admin.agentHosts.workspaces.stopDone'))
    await loadWorkspaces()
  } catch (error) {
    Message.error(getErrorMessage(error))
  }
}

const pendingDestroy = ref<AgentWorkspaceItem | null>(null)
const purgeVolume = ref(false)

async function confirmDestroyWorkspace() {
  const row = pendingDestroy.value
  if (!row) return
  try {
    await destroyAgentWorkspace(row.id, purgeVolume.value)
    Message.success(t('admin.agentHosts.workspaces.destroyDone'))
    await loadWorkspaces()
  } catch (error) {
    Message.error(getErrorMessage(error))
  } finally {
    pendingDestroy.value = null
    purgeVolume.value = false
  }
}

onMounted(() => {
  loadHosts()
  loadWorkspaces()
})
</script>

<template>
  <section class="ah-page">
    <AdminPageHero
      :kicker="t('admin.agentHosts.kicker')"
      :title="t('admin.agentHosts.title')"
      :description="t('admin.agentHosts.pageDescription')"
    />

    <nav class="ah-tabs">
      <button
        v-for="tab in tabs"
        :key="tab.key"
        type="button"
        :class="{ 'is-on': activeTab === tab.key }"
        @click="activeTab = tab.key"
      >
        {{ tab.label }}
      </button>
    </nav>

    <!-- 工作机 -->
    <template v-if="activeTab === 'hosts'">
      <div v-if="stats" class="ah-stats">
        <AppCard variant="surface" padding="medium">
          <div class="ah-stat">
            <span class="ah-stat__label">{{ t('admin.agentHosts.stats.total') }}</span>
            <strong>{{ stats.total }}</strong>
          </div>
        </AppCard>
        <AppCard variant="surface" padding="medium">
          <div class="ah-stat">
            <span class="ah-stat__label">{{ t('admin.agentHosts.stats.healthy') }}</span>
            <strong class="is-ok">{{ stats.healthy }}</strong>
          </div>
        </AppCard>
        <AppCard variant="surface" padding="medium">
          <div class="ah-stat">
            <span class="ah-stat__label">{{ t('admin.agentHosts.stats.offline') }}</span>
            <strong class="is-bad">{{ stats.offline }}</strong>
          </div>
        </AppCard>
        <AppCard variant="surface" padding="medium">
          <div class="ah-stat">
            <span class="ah-stat__label">{{ t('admin.agentHosts.stats.capacity') }}</span>
            <strong>{{ stats.container_count }} / {{ stats.max_containers }}</strong>
          </div>
        </AppCard>
        <AppCard variant="surface" padding="medium">
          <div class="ah-stat">
            <span class="ah-stat__label">{{ t('admin.agentHosts.stats.workspaces') }}</span>
            <strong>{{ stats.workspaces }}</strong>
          </div>
        </AppCard>
      </div>

      <div class="ah-toolbar">
        <AppButton variant="primary" @click="createOpen = true">
          {{ t('admin.agentHosts.actions.create') }}
        </AppButton>
        <AppButton variant="outline" :loading="probing" @click="probeAll">
          {{ t('admin.agentHosts.actions.probeAll') }}
        </AppButton>
        <span class="ah-toolbar__hint">{{ t('admin.agentHosts.hostHint') }}</span>
      </div>

      <AppEmpty
        v-if="!hostsLoading && hosts.length === 0"
        variant="inline"
        :title="t('admin.agentHosts.empty.title')"
        :hint="t('admin.agentHosts.empty.hint')"
      />

      <div v-else class="ah-table-wrap">
        <table class="ah-table">
          <thead>
            <tr>
              <th>{{ t('admin.agentHosts.columns.name') }}</th>
              <th>{{ t('admin.agentHosts.columns.endpoint') }}</th>
              <th>{{ t('admin.agentHosts.columns.status') }}</th>
              <th>{{ t('admin.agentHosts.columns.capacity') }}</th>
              <th>{{ t('admin.agentHosts.columns.heartbeat') }}</th>
              <th class="is-actions">{{ t('admin.agentHosts.columns.actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="host in hosts" :key="host.id" :class="{ 'is-off': !host.enabled }">
              <td>
                <div class="ah-name">{{ host.name || t('admin.agentHosts.unnamed') }}</div>
                <div class="ah-sub">{{ host.region || '-' }}</div>
              </td>
              <td class="ah-mono">{{ host.endpoint }}</td>
              <td>
                <AppTag :variant="statusVariant(host.status)" size="small">
                  {{ statusLabel(host.status) }}
                </AppTag>
                <AppTag v-if="!host.enabled" variant="neutral" size="small">
                  {{ t('admin.agentHosts.disabled') }}
                </AppTag>
              </td>
              <td>
                <div class="ah-cap">
                  <span>{{ host.container_count }} / {{ host.max_containers }}</span>
                  <span class="ah-cap__bar">
                    <i :style="{ width: `${Math.min(100, host.utilization * 100)}%` }" />
                  </span>
                </div>
                <div class="ah-sub">
                  {{
                    t('admin.agentHosts.workspacesCount', {
                      count: Object.values(host.workspaces || {}).reduce((a, b) => a + b, 0),
                    })
                  }}
                </div>
              </td>
              <td class="ah-sub">{{ formatNaiveUtcIso(host.last_heartbeat_at) || '-' }}</td>
              <td class="is-actions">
                <div class="ah-actions">
                  <AppButton variant="text" size="small" @click="probeOne(host)">
                    {{ t('admin.agentHosts.actions.probe') }}
                  </AppButton>
                  <AppButton variant="text" size="small" @click="setDraining(host)">
                    {{
                      host.status === 'draining'
                        ? t('admin.agentHosts.actions.resume')
                        : t('admin.agentHosts.actions.drain')
                    }}
                  </AppButton>
                  <AppButton variant="text" size="small" @click="toggleEnabled(host)">
                    {{
                      host.enabled
                        ? t('admin.agentHosts.actions.disable')
                        : t('admin.agentHosts.actions.enable')
                    }}
                  </AppButton>
                  <AppButton variant="text" size="small" status="danger" @click="pendingDelete = host">
                    {{ t('admin.agentHosts.actions.remove') }}
                  </AppButton>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <!-- 会员工作区 -->
    <template v-else>
      <div class="ah-toolbar">
        <select v-model="workspaceStatus" class="ah-select" @change="applyWorkspaceFilters">
          <option v-for="opt in workspaceStatusOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </option>
        </select>
        <input
          v-model="keyword"
          class="ah-input"
          :placeholder="t('admin.agentHosts.workspaces.searchPlaceholder')"
          @keyup.enter="applyWorkspaceFilters"
        />
        <AppButton variant="outline" @click="applyWorkspaceFilters">
          {{ t('admin.agentHosts.workspaces.search') }}
        </AppButton>
      </div>

      <AppEmpty
        v-if="!workspacesLoading && workspaces.length === 0"
        variant="inline"
        :title="t('admin.agentHosts.workspaces.emptyTitle')"
        :hint="t('admin.agentHosts.workspaces.emptyHint')"
      />

      <div v-else class="ah-table-wrap">
        <table class="ah-table">
          <thead>
            <tr>
              <th>{{ t('admin.agentHosts.columns.account') }}</th>
              <th>{{ t('admin.agentHosts.columns.status') }}</th>
              <th>{{ t('admin.agentHosts.columns.host') }}</th>
              <th>{{ t('admin.agentHosts.columns.spec') }}</th>
              <th>{{ t('admin.agentHosts.columns.lastActive') }}</th>
              <th class="is-actions">{{ t('admin.agentHosts.columns.actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in workspaces" :key="row.id">
              <td>
                <div class="ah-name">{{ row.account_name || row.account_email || '-' }}</div>
                <div class="ah-sub">{{ row.account_email }}</div>
              </td>
              <td>
                <AppTag :variant="workspaceStatusVariant(row.status)" size="small">
                  {{ t(`admin.agentHosts.workspaceStatus.${row.status}`) }}
                </AppTag>
                <div v-if="row.last_error" class="ah-err" :title="row.last_error">
                  {{ row.last_error }}
                </div>
              </td>
              <td>
                <div>{{ row.host_name || '-' }}</div>
                <div class="ah-sub ah-mono">{{ row.container_name || '-' }}</div>
              </td>
              <td class="ah-sub">
                {{ row.vcpu }}C / {{ Math.round(row.mem_mb / 1024) }}G / {{ row.disk_gb }}GB
              </td>
              <td class="ah-sub">{{ formatNaiveUtcIso(row.last_active_at) || '-' }}</td>
              <td class="is-actions">
                <div class="ah-actions">
                  <AppButton
                    v-if="row.status === 'running'"
                    variant="text"
                    size="small"
                    @click="stopWorkspace(row)"
                  >
                    {{ t('admin.agentHosts.workspaces.stop') }}
                  </AppButton>
                  <AppButton
                    v-if="row.status !== 'destroyed'"
                    variant="text"
                    size="small"
                    status="danger"
                    @click="pendingDestroy = row"
                  >
                    {{ t('admin.agentHosts.workspaces.destroy') }}
                  </AppButton>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <AppPagination
        :current="page"
        :page-size="pageSize"
        :total="total"
        show-total
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
    </template>

    <!-- 登记工作机 -->
    <AppModal
      v-model:visible="createOpen"
      :title="t('admin.agentHosts.create.title')"
      :ok-text="t('admin.agentHosts.create.submit')"
      @ok="submitCreate"
    >
      <div class="ah-form">
        <label>
          <span>{{ t('admin.agentHosts.create.name') }}</span>
          <input v-model="createForm.name" class="ah-input" :placeholder="t('admin.agentHosts.create.namePlaceholder')" />
        </label>
        <label>
          <span>{{ t('admin.agentHosts.create.endpoint') }}</span>
          <input v-model="createForm.endpoint" class="ah-input" placeholder="https://10.0.1.11:8790" />
        </label>
        <label>
          <span>{{ t('admin.agentHosts.create.region') }}</span>
          <input v-model="createForm.region" class="ah-input" :placeholder="t('admin.agentHosts.create.regionPlaceholder')" />
        </label>
        <label>
          <span>{{ t('admin.agentHosts.create.token') }}</span>
          <input
            v-model="createForm.auth_token"
            type="password"
            class="ah-input"
            :placeholder="t('admin.agentHosts.create.tokenPlaceholder')"
          />
        </label>
        <label>
          <span>{{ t('admin.agentHosts.create.maxContainers') }}</span>
          <input v-model.number="createForm.max_containers" type="number" min="1" max="200" class="ah-input" />
        </label>
        <p class="ah-hint">{{ t('admin.agentHosts.create.hint') }}</p>
      </div>
    </AppModal>

    <!-- 删除工作机（防呆：有工作区时后端会拒绝） -->
    <AppConfirmModal
      :visible="Boolean(pendingDelete)"
      :title="t('admin.agentHosts.delete.title')"
      :message="t('admin.agentHosts.delete.description', { name: pendingDelete?.name || pendingDelete?.endpoint || '' })"
      :confirm-text="t('admin.agentHosts.delete.confirm')"
      @cancel="pendingDelete = null"
      @confirm="confirmDeleteHost"
    />

    <!-- 销毁工作区（默认保留卷） -->
    <AppConfirmModal
      :visible="Boolean(pendingDestroy)"
      :title="t('admin.agentHosts.workspaces.destroyTitle')"
      :message="t('admin.agentHosts.workspaces.destroyDescription')"
      :confirm-text="t('admin.agentHosts.workspaces.destroyConfirm')"
      @cancel="pendingDestroy = null"
      @confirm="confirmDestroyWorkspace"
    >
      <label class="ah-purge">
        <input v-model="purgeVolume" type="checkbox" />
        <span>{{ t('admin.agentHosts.workspaces.purgeVolume') }}</span>
      </label>
    </AppConfirmModal>
  </section>
</template>

<style scoped>
.ah-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  color: var(--aicss-text);
}
.ah-tabs {
  display: inline-flex;
  align-self: flex-start;
  gap: 2px;
  padding: 3px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
}
.ah-tabs button {
  height: 32px;
  padding: 0 18px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--aicss-muted);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.ah-tabs button.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-text);
  box-shadow: 0 1px 2px rgb(0 0 0 / 8%);
}
.ah-stats {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 12px;
}
.ah-stat {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.ah-stat__label {
  font-size: 12px;
  color: var(--aicss-muted);
}
.ah-stat strong {
  font-size: 22px;
  font-weight: 600;
}
.ah-stat strong.is-ok {
  color: var(--aicss-success);
}
.ah-stat strong.is-bad {
  color: var(--aicss-danger);
}
.ah-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.ah-toolbar__hint {
  font-size: 12px;
  color: var(--aicss-muted);
}
.ah-table-wrap {
  overflow-x: auto;
  border: 1px solid var(--aicss-border);
  border-radius: 12px;
  background: var(--aicss-surface);
}
.ah-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.ah-table th,
.ah-table td {
  padding: 10px 12px;
  text-align: left;
  vertical-align: top;
  border-bottom: 1px solid var(--aicss-border);
}
.ah-table th {
  font-weight: 500;
  font-size: 12px;
  color: var(--aicss-muted);
  background: var(--aicss-surface-2);
}
.ah-table tr:last-child td {
  border-bottom: 0;
}
.ah-table tr.is-off {
  opacity: 0.55;
}
.ah-table .is-actions {
  text-align: right;
  white-space: nowrap;
}
.ah-name {
  font-weight: 500;
}
.ah-sub {
  font-size: 12px;
  color: var(--aicss-muted);
}
.ah-mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
.ah-cap {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 110px;
}
.ah-cap__bar {
  display: block;
  height: 4px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  overflow: hidden;
}
.ah-cap__bar i {
  display: block;
  height: 100%;
  background: var(--aicss-accent);
}
.ah-actions {
  display: inline-flex;
  gap: 2px;
  flex-wrap: wrap;
  justify-content: flex-end;
}
.ah-err {
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--aicss-danger);
}
.ah-select,
.ah-input {
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--aicss-border);
  border-radius: 8px;
  background: var(--aicss-surface);
  color: var(--aicss-text);
  font: inherit;
  font-size: 13px;
}
.ah-input {
  min-width: 220px;
}
.ah-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ah-form label {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
}
.ah-form label span {
  color: var(--aicss-muted);
  font-size: 12px;
}
.ah-hint {
  font-size: 12px;
  color: var(--aicss-muted);
  line-height: 1.6;
}
.ah-purge {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--aicss-danger);
}
</style>
