<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import AppPagination from '@/shared/components/AppPagination.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import {
  listAdminApps,
  updateAdminAppMetadata,
  type AdminAppRecord,
} from '@/admin/services/admin-apps'
import {
  listSubPoolDefinitions,
  type SubPoolDefinition,
} from '@/admin/services/sub-pool-definition'
import type { AgentMetadata } from '@/shared/models/app'
import { getErrorMessage } from '@/shared/utils/error'
import { useAdminStore } from '@/shared/stores/admin'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'

const { t } = useI18n()
const adminStore = useAdminStore()
const canManage = computed(() => adminStore.hasPermission('agent_pool:manage'))

const loading = ref(false)
const actionLoading = ref(false)
const apps = ref<AdminAppRecord[]>([])
const pools = ref<SubPoolDefinition[]>([])
const total = ref(0)
const filters = ref({
  search: '',
  status: 'all',
  current_page: 1,
  page_size: 20,
})

const modalVisible = ref(false)
const editingApp = ref<AdminAppRecord | null>(null)
const form = ref({
  primary_pool: 'general',
  secondary_pools: [] as string[],
  capabilities: [] as string[],
  task_types: [] as string[],
  risk_level: 'safe' as AgentMetadata['risk_level'],
  cost_level: 'medium' as AgentMetadata['cost_level'],
  routing_priority: 50,
  enabled: true,
})

const poolOptions = computed(() =>
  pools.value
    .filter((pool) => pool.enabled)
    .map((pool) => ({ value: pool.name, label: pool.label || pool.name })),
)

const poolLabel = (name: string) =>
  pools.value.find((pool) => pool.name === name)?.label || name || '-'

const statusLabel = (status?: string) => {
  if (status === 'published') return t('admin.poolGovernance.agentRouting.statusPublished')
  if (status === 'draft') return t('admin.poolGovernance.agentRouting.statusDraft')
  if (status === 'offline') return t('admin.poolGovernance.agentRouting.statusOffline')
  return status || '-'
}

const riskLabel = (risk?: string) =>
  t(`admin.poolGovernance.agentRouting.riskLabels.${risk || 'safe'}`)

const costLabel = (cost?: string) =>
  t(`admin.poolGovernance.agentRouting.costLabels.${cost || 'medium'}`)

const loadPools = async () => {
  try {
    const res = await listSubPoolDefinitions({
      pool_type: 'agent',
      current_page: 1,
      page_size: 100,
    })
    pools.value = res.data.list || []
  } catch {
    pools.value = []
  }
}

const loadApps = async () => {
  loading.value = true
  try {
    const result = await listAdminApps({
      current_page: filters.value.current_page,
      page_size: filters.value.page_size,
      search: filters.value.search || undefined,
      status: filters.value.status,
    })
    apps.value = result.list || []
    total.value = result.paginator?.total_record || 0
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.poolGovernance.agentRouting.loadFailed')))
  } finally {
    loading.value = false
  }
}

const { page, pageSize } = paginationFromState(filters)
const { onPageChange, onPageSizeChange } = usePagination({
  page,
  pageSize,
  total,
  reload: loadApps,
})

const handleSearch = () => {
  filters.value.current_page = 1
  void loadApps()
}

const openEdit = (app: AdminAppRecord) => {
  const metadata = app.agent_metadata || ({} as Partial<AgentMetadata>)
  editingApp.value = app
  form.value = {
    primary_pool: metadata.primary_pool || 'general',
    secondary_pools: [...(metadata.secondary_pools || [])],
    capabilities: [...(metadata.capabilities || [])],
    task_types: [...(metadata.task_types || [])],
    risk_level: metadata.risk_level || 'safe',
    cost_level: metadata.cost_level || 'medium',
    routing_priority: metadata.routing_priority ?? 50,
    enabled: metadata.enabled !== false,
  }
  modalVisible.value = true
}

const submit = async () => {
  if (!editingApp.value) return
  actionLoading.value = true
  try {
    const base = (editingApp.value.agent_metadata || {}) as AgentMetadata
    await updateAdminAppMetadata(editingApp.value.id, {
      ...base,
      primary_pool: form.value.primary_pool,
      secondary_pools: form.value.secondary_pools,
      capabilities: form.value.capabilities,
      task_types: form.value.task_types,
      risk_level: form.value.risk_level,
      cost_level: form.value.cost_level,
      routing_priority: form.value.routing_priority,
      enabled: form.value.enabled,
    })
    Message.success(t('admin.poolGovernance.agentRouting.saved'))
    modalVisible.value = false
    await loadApps()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.poolGovernance.agentRouting.saveFailed')))
  } finally {
    actionLoading.value = false
  }
}

onMounted(() => {
  void loadPools()
  void loadApps()
})
</script>

<template>
  <section class="space-y-4">
    <div class="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-sm leading-6 text-slate-600">
      {{ t('admin.poolGovernance.agentRouting.explainer') }}
    </div>

    <div class="flex flex-wrap items-center gap-3">
      <a-input
        v-model="filters.search"
        :placeholder="t('admin.poolGovernance.agentRouting.searchPlaceholder')"
        allow-clear
        style="width: 240px"
        @press-enter="handleSearch"
      />
      <a-select v-model="filters.status" style="width: 140px">
        <a-option value="all">{{ t('admin.poolGovernance.agentRouting.statusAll') }}</a-option>
        <a-option value="published">{{ t('admin.poolGovernance.agentRouting.statusPublished') }}</a-option>
        <a-option value="draft">{{ t('admin.poolGovernance.agentRouting.statusDraft') }}</a-option>
        <a-option value="offline">{{ t('admin.poolGovernance.agentRouting.statusOffline') }}</a-option>
      </a-select>
      <a-button type="primary" :loading="loading" @click="handleSearch">
        {{ t('common.actions.search') }}
      </a-button>
      <a-button :loading="loading" @click="loadApps">
        {{ t('common.actions.refresh') }}
      </a-button>
    </div>

<AppTableScroll>
        <div class="overflow-x-auto rounded-xl border border-slate-200 bg-white">
      <table class="w-full text-left text-sm">
        <thead class="bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
          <tr>
            <th class="px-4 py-3">{{ t('admin.poolGovernance.agentRouting.columns.app') }}</th>
            <th class="px-4 py-3">{{ t('admin.poolGovernance.agentRouting.columns.status') }}</th>
            <th class="px-4 py-3">{{ t('admin.poolGovernance.agentRouting.columns.pool') }}</th>
            <th class="px-4 py-3">{{ t('admin.poolGovernance.agentRouting.columns.risk') }}</th>
            <th class="px-4 py-3">{{ t('admin.poolGovernance.agentRouting.columns.cost') }}</th>
            <th class="px-4 py-3">{{ t('admin.poolGovernance.agentRouting.columns.priority') }}</th>
            <th class="px-4 py-3">{{ t('admin.poolGovernance.agentRouting.columns.capabilities') }}</th>
            <th class="px-4 py-3">{{ t('admin.poolGovernance.agentRouting.columns.enabled') }}</th>
            <th class="px-4 py-3 text-right">{{ t('admin.poolGovernance.agentRouting.columns.actions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!apps.length">
            <td colspan="9" class="px-4 py-10 text-center text-slate-400">
              {{ t('admin.poolGovernance.agentRouting.empty') }}
            </td>
          </tr>
          <tr v-for="app in apps" :key="app.id" class="border-t border-slate-100">
            <td class="px-4 py-3">
              <p class="font-medium text-slate-900">{{ app.name }}</p>
              <p class="text-xs text-slate-400">{{ app.id }}</p>
            </td>
            <td class="px-4 py-3 text-slate-600">
              {{ statusLabel(app.status) }}
              <a-tag v-if="app.is_public" size="small" color="arcoblue" class="ml-1">
                {{ t('admin.poolGovernance.agentRouting.public') }}
              </a-tag>
            </td>
            <td class="px-4 py-3">
              <a-tag size="small">{{ poolLabel(app.agent_metadata?.primary_pool || 'general') }}</a-tag>
            </td>
            <td class="px-4 py-3 text-slate-600">{{ riskLabel(app.agent_metadata?.risk_level) }}</td>
            <td class="px-4 py-3 text-slate-600">{{ costLabel(app.agent_metadata?.cost_level) }}</td>
            <td class="px-4 py-3 text-slate-600">{{ app.agent_metadata?.routing_priority ?? 50 }}</td>
            <td class="px-4 py-3">
              <div class="flex max-w-[260px] flex-wrap gap-1">
                <a-tag
                  v-for="capability in app.agent_metadata?.capabilities || []"
                  :key="capability"
                  size="small"
                  color="cyan"
                >
                  {{ capability }}
                </a-tag>
                <span v-if="!(app.agent_metadata?.capabilities || []).length" class="text-slate-300">-</span>
              </div>
            </td>
            <td class="px-4 py-3">
              <a-tag :color="app.agent_metadata?.enabled !== false ? 'green' : 'gray'" size="small">
                {{ app.agent_metadata?.enabled !== false ? t('common.yes') : t('common.no') }}
              </a-tag>
            </td>
            <td class="px-4 py-3 text-right">
              <a-button
                v-if="canManage"
                size="small"
                :disabled="app.is_system"
                :title="app.is_system ? t('admin.apps.systemLockHint') : undefined"
                @click="openEdit(app)"
              >
                {{ t('admin.poolGovernance.agentRouting.edit') }}
              </a-button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    </AppTableScroll>

    <div class="flex justify-end">
      <AppPagination
        :total="total"
        :current="filters.current_page"
        :page-size="filters.page_size"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
    </div>

    <a-modal
      v-model:visible="modalVisible"
      :title="t('admin.poolGovernance.agentRouting.editTitle', { name: editingApp?.name || '' })"
      :ok-loading="actionLoading"
      :mask-closable="false"
      @ok="submit"
    >
      <a-form :model="form" layout="vertical">
        <a-form-item :label="t('admin.poolGovernance.agentRouting.primaryPool')" field="primary_pool">
          <a-select v-model="form.primary_pool" allow-search>
            <a-option v-for="pool in poolOptions" :key="pool.value" :value="pool.value">
              {{ pool.label }}
            </a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.poolGovernance.agentRouting.secondaryPools')" field="secondary_pools">
          <a-select v-model="form.secondary_pools" multiple allow-search>
            <a-option v-for="pool in poolOptions" :key="pool.value" :value="pool.value">
              {{ pool.label }}
            </a-option>
          </a-select>
        </a-form-item>
        <div class="grid gap-3 md:grid-cols-3">
          <a-form-item :label="t('admin.poolGovernance.agentRouting.riskLevel')" field="risk_level">
            <a-select v-model="form.risk_level">
              <a-option value="safe">{{ riskLabel('safe') }}</a-option>
              <a-option value="medium">{{ riskLabel('medium') }}</a-option>
              <a-option value="high">{{ riskLabel('high') }}</a-option>
            </a-select>
          </a-form-item>
          <a-form-item :label="t('admin.poolGovernance.agentRouting.costLevel')" field="cost_level">
            <a-select v-model="form.cost_level">
              <a-option value="low">{{ costLabel('low') }}</a-option>
              <a-option value="medium">{{ costLabel('medium') }}</a-option>
              <a-option value="high">{{ costLabel('high') }}</a-option>
            </a-select>
          </a-form-item>
          <a-form-item :label="t('admin.poolGovernance.agentRouting.routingPriority')" field="routing_priority">
            <a-input-number v-model="form.routing_priority" :min="0" :max="1000" class="w-full" />
          </a-form-item>
        </div>
        <a-form-item :label="t('admin.poolGovernance.agentRouting.capabilities')" field="capabilities">
          <a-select v-model="form.capabilities" multiple allow-search allow-create />
        </a-form-item>
        <a-form-item :label="t('admin.poolGovernance.agentRouting.taskTypes')" field="task_types">
          <a-select v-model="form.task_types" multiple allow-search allow-create />
        </a-form-item>
        <a-form-item>
          <a-checkbox v-model="form.enabled">{{ t('admin.poolGovernance.agentRouting.enabledHint') }}</a-checkbox>
        </a-form-item>
      </a-form>
    </a-modal>
  </section>
</template>
