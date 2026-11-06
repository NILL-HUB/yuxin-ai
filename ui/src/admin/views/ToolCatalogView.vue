<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import ToolLifecyclePanel from '@/admin/components/ToolLifecyclePanel.vue'
import ToolProposalHistoryPanel from '@/admin/components/ToolProposalHistoryPanel.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import {
  getToolCatalogStats,
  listToolCatalog,
  setToolCatalogStatus,
  syncToolCatalog,
} from '@/admin/services/admin-tool-market'

interface CatalogItem {
  id: string
  source: string
  external_id: string
  name: string
  title: string
  description: string
  transport_kind: string
  version: string
  status: string
  risk_hints: Record<string, unknown>
  repository_url: string
  publisher_name: string
}

const { t } = useI18n()
const activeTab = ref<'catalog' | 'proposals' | 'lifecycle'>('catalog')
const loading = ref(false)
const syncing = ref(false)
const acting = ref('')
const items = ref<CatalogItem[]>([])
const stats = ref<{
  total: number
  status_distribution: Record<string, number>
  last_sync: { last_synced_at: number | null; last_error: string; item_count: number }
} | null>(null)

const filters = reactive({ keyword: '', status: '', transport_kind: '' })
const paginator = ref({ current_page: 1, page_size: 20, total_record: 0 })
const { page, pageSize } = paginationFromState(paginator)

const statusOptions = computed(() => [
  { value: 'discovered', label: t('admin.toolMarket.status.discovered') },
  { value: 'approved', label: t('admin.toolMarket.status.approved') },
  { value: 'installed', label: t('admin.toolMarket.status.installed') },
  { value: 'rejected', label: t('admin.toolMarket.status.rejected') },
  { value: 'stale', label: t('admin.toolMarket.status.stale') },
])

const transportOptions = computed(() => [
  { value: 'remote', label: t('admin.toolMarket.transport.remote') },
  { value: 'package', label: t('admin.toolMarket.transport.package') },
])

const load = async () => {
  loading.value = true
  try {
    const resp = await listToolCatalog({
      current_page: paginator.value.current_page,
      page_size: paginator.value.page_size,
      keyword: filters.keyword,
      status: filters.status,
      transport_kind: filters.transport_kind,
    })
    items.value = (resp.data?.list || []) as CatalogItem[]
    paginator.value.total_record = resp.data?.paginator?.total_record || 0
    stats.value = (await getToolCatalogStats()).data
  } catch {
    Message.error(t('admin.toolMarket.loadFailed'))
    items.value = []
  } finally {
    loading.value = false
  }
}

const { onPageChange, onPageSizeChange } = usePagination({
  page,
  pageSize,
  total: computed(() => paginator.value.total_record),
  reload: load,
})

const runSync = async () => {
  syncing.value = true
  try {
    const resp = await syncToolCatalog()
    const count = Number(resp.data?.upserted || 0)
    Message.success(t('admin.toolMarket.syncSuccess', { count }))
    await load()
  } catch {
    Message.error(t('admin.toolMarket.loadFailed'))
  } finally {
    syncing.value = false
  }
}

const setStatus = async (item: CatalogItem, status: 'approved' | 'rejected') => {
  acting.value = `${status}:${item.id}`
  try {
    await setToolCatalogStatus(item.id, status)
    Message.success(t('admin.toolMarket.statusUpdated'))
    await load()
  } catch {
    Message.error(t('admin.toolMarket.statusUpdated'))
  } finally {
    acting.value = ''
  }
}

const statusVariant = (status: string) => {
  if (status === 'approved' || status === 'installed') return 'success'
  if (status === 'rejected') return 'danger'
  if (status === 'stale') return 'warning'
  return 'neutral'
}

const riskLabels = (hints: Record<string, unknown>) => {
  const labels: string[] = []
  if (hints?.requires_credentials) labels.push(t('admin.toolMarket.risk.credentials'))
  if (hints?.local_execution) labels.push(t('admin.toolMarket.risk.localExecution'))
  return labels
}

const lastSyncText = computed(() => {
  const ts = stats.value?.last_sync?.last_synced_at
  return ts ? new Date(ts * 1000).toLocaleString() : '—'
})

onMounted(load)
</script>

<template>
  <AppPageScroll>
    <div class="flex flex-col gap-4 p-4">
      <header class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 class="text-lg font-semibold text-text">{{ t('admin.toolMarket.title') }}</h1>
          <p class="mt-1 text-sm text-muted">{{ t('admin.toolMarket.subtitle') }}</p>
        </div>
        <div class="flex items-center gap-2">
          <AppButton variant="secondary" :loading="loading" @click="load">
            {{ t('admin.toolMarket.actions.refresh') }}
          </AppButton>
          <AppButton variant="primary" :loading="syncing" @click="runSync">
            {{ t('admin.toolMarket.actions.sync') }}
          </AppButton>
        </div>
      </header>

      <a-tabs v-model:active-key="activeTab" type="rounded">
        <a-tab-pane key="catalog" :title="t('admin.toolMarket.tabs.catalog')">
          <div class="flex flex-col gap-4">
      <div class="grid gap-3 sm:grid-cols-3">
        <AppCard variant="outline" padding="medium">
          <div class="text-xs text-subtle">{{ t('admin.toolMarket.stats.total') }}</div>
          <div class="mt-1 text-xl font-semibold text-text">{{ stats?.total ?? 0 }}</div>
        </AppCard>
        <AppCard variant="outline" padding="medium">
          <div class="text-xs text-subtle">{{ t('admin.toolMarket.stats.lastSync') }}</div>
          <div class="mt-1 text-sm font-medium text-text">{{ lastSyncText }}</div>
        </AppCard>
        <AppCard variant="outline" padding="medium">
          <div class="text-xs text-subtle">{{ t('admin.toolMarket.stats.lastError') }}</div>
          <div class="mt-1 truncate text-sm text-text" :title="stats?.last_sync?.last_error">
            {{ stats?.last_sync?.last_error || '—' }}
          </div>
        </AppCard>
      </div>

      <div class="flex flex-wrap items-center gap-2">
        <a-input
          v-model="filters.keyword"
          allow-clear
          :placeholder="t('admin.toolMarket.filters.keyword')"
          class="w-64"
          @press-enter="load"
        />
        <a-select
          v-model="filters.status"
          :placeholder="t('admin.toolMarket.filters.statusAll')"
          allow-clear
          class="w-40"
          @change="load"
        >
          <a-option v-for="opt in statusOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
        <a-select
          v-model="filters.transport_kind"
          :placeholder="t('admin.toolMarket.filters.transportAll')"
          allow-clear
          class="w-40"
          @change="load"
        >
          <a-option v-for="opt in transportOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
        <AppButton variant="outline" @click="load">
          {{ t('admin.toolMarket.filters.keyword') }}
        </AppButton>
      </div>

      <a-spin :loading="loading" class="block">
        <AppEmpty v-if="!loading && !items.length" :title="t('admin.toolMarket.empty')" />
        <div v-else class="flex flex-col gap-3">
          <AppCard v-for="item in items" :key="item.id" variant="outline" padding="medium">
            <template #title>
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-medium text-text">{{ item.title || item.name }}</span>
                <AppTag :variant="statusVariant(item.status)">
                  {{ t(`admin.toolMarket.status.${item.status}`) }}
                </AppTag>
                <AppTag v-if="item.transport_kind" variant="info">
                  {{ t(`admin.toolMarket.transport.${item.transport_kind}`) }}
                </AppTag>
                <AppTag v-if="item.version" variant="neutral">v{{ item.version }}</AppTag>
              </div>
            </template>

            <p v-if="item.description" class="text-sm text-muted">{{ item.description }}</p>
            <div class="mt-2 flex flex-wrap items-center gap-2 text-xs text-subtle">
              <code class="rounded bg-surface-2 px-1.5 py-0.5">{{ item.external_id }}</code>
              <span v-if="item.publisher_name">{{ item.publisher_name }}</span>
              <AppTag
                v-for="label in riskLabels(item.risk_hints)"
                :key="label"
                variant="warning"
              >
                {{ label }}
              </AppTag>
            </div>

            <div class="mt-3 flex flex-wrap gap-2">
              <AppButton
                v-if="item.status === 'discovered'"
                variant="primary"
                size="small"
                :loading="acting === `approved:${item.id}`"
                @click="setStatus(item, 'approved')"
              >
                {{ t('admin.toolMarket.actions.approve') }}
              </AppButton>
              <AppButton
                v-if="item.status === 'discovered' || item.status === 'approved'"
                variant="danger"
                size="small"
                :loading="acting === `rejected:${item.id}`"
                @click="setStatus(item, 'rejected')"
              >
                {{ t('admin.toolMarket.actions.reject') }}
              </AppButton>
              <a
                v-if="item.repository_url"
                :href="item.repository_url"
                target="_blank"
                rel="noopener noreferrer"
                class="text-xs text-primary underline"
              >
                {{ item.repository_url }}
              </a>
            </div>
          </AppCard>
        </div>
      </a-spin>

      <AppPagination
        :total="paginator.total_record"
        :current="paginator.current_page"
        :page-size="paginator.page_size"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
          </div>
        </a-tab-pane>
        <a-tab-pane key="proposals" :title="t('admin.toolMarket.tabs.proposals')">
          <ToolProposalHistoryPanel />
        </a-tab-pane>
        <a-tab-pane key="lifecycle" :title="t('admin.toolMarket.tabs.lifecycle')">
          <ToolLifecyclePanel />
        </a-tab-pane>
      </a-tabs>
    </div>
  </AppPageScroll>
</template>
