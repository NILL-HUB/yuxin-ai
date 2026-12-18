<script setup lang="ts">
/**
 * 工具目录 · 目录页签：外部 MCP 目录索引（同步、评估、通过/拒绝）。
 *
 * 指标卡回答「有多少、多少待评估、多少已通过/已安装」；同步状态条按来源显示
 * 上次同步与错误（旧页面读不存在的 stats.last_sync，导致永远显示空）；
 * 条目卡把风险提示与操作放在同一行，external_id/仓库链接不再铺满正文。
 */
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'

import AdminMetricCard from '@/admin/components/AdminMetricCard.vue'
import AdminMetricGrid from '@/admin/components/AdminMetricGrid.vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppModal from '@/shared/components/AppModal.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import { formatTimestamp } from '@/shared/utils/time-formatter'
import { getErrorMessage } from '@/shared/utils/error'
import {
  getToolCatalogStats,
  importModelScopeTools,
  listToolCatalog,
  searchModelScopeTools,
  setToolCatalogStatus,
  syncToolCatalog,
} from '@/admin/services/admin-tool-market'
import { latestSyncOf, type SourceSyncState } from '@/admin/utils/tool-market-format'
import { relativePartsFromSeconds } from '@/admin/utils/relative-time'
import { formatNumber } from '@/admin/utils/number-format'

interface CatalogItem {
  id: string
  source: string
  kind: string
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
  publisher_verified?: boolean
  last_seen_at?: number | null
}

interface CatalogSearchItem {
  kind: 'mcp' | 'skill'
  external_id: string
  name: string
  title: string
  description: string
  category: string
  license: string
  source_url: string
  popularity: number
  transport_kind: string
  transport_spec: Record<string, unknown>
  risk_hints: Record<string, unknown>
  has_scripts: boolean | null
}

interface CatalogStats {
  total: number
  status_distribution: Record<string, number>
  enabled_sources: string[]
  sources: SourceSyncState[]
}

const { t } = useI18n()

const loading = ref(true)
const syncing = ref(false)
const acting = ref('')
const items = ref<CatalogItem[]>([])
const stats = ref<CatalogStats | null>(null)
const filters = reactive({ keyword: '', status: '', transport_kind: '' })
const paginator = ref({ current_page: 1, page_size: 20, total_record: 0 })
const { page, pageSize } = paginationFromState(paginator)

const STATUSES = ['discovered', 'approved', 'installed', 'rejected', 'stale'] as const

const statusTabs = computed(() => [
  { key: '', label: t('admin.toolMarket.filterAll'), count: stats.value?.total ?? 0 },
  ...STATUSES.map((status) => ({
    key: status,
    label: t(`admin.toolMarket.status.${status}`),
    count: stats.value?.status_distribution?.[status] ?? 0,
  })),
])

const transportOptions = computed(() => [
  { value: 'remote', label: t('admin.toolMarket.transport.remote') },
  { value: 'package', label: t('admin.toolMarket.transport.package') },
])

const metricCards = computed(() => [
  {
    key: 'total',
    label: t('admin.toolMarket.stats.total'),
    value: formatNumber(stats.value?.total ?? 0),
    hint: '',
  },
  {
    key: 'discovered',
    label: t('admin.toolMarket.stats.discovered'),
    value: formatNumber(stats.value?.status_distribution?.discovered ?? 0),
    hint: '',
  },
  {
    key: 'approved',
    label: t('admin.toolMarket.stats.approved'),
    value: formatNumber(stats.value?.status_distribution?.approved ?? 0),
    hint: '',
  },
  {
    key: 'installed',
    label: t('admin.toolMarket.stats.installed'),
    value: formatNumber(stats.value?.status_distribution?.installed ?? 0),
    hint: '',
  },
])

const syncSources = computed(() => stats.value?.sources || [])
const latestSync = computed(() => latestSyncOf(syncSources.value))
const hasEnabledSource = computed(() => (stats.value?.enabled_sources || []).length > 0)

const relativeText = (ts?: number | null): string => {
  const parts = relativePartsFromSeconds(ts)
  if (!parts) return ''
  if (parts.unit === 'now') return t('admin.toolMarket.relative.now')
  if (parts.unit === 'minute') return t('admin.toolMarket.relative.minutes', { n: parts.value })
  if (parts.unit === 'hour') return t('admin.toolMarket.relative.hours', { n: parts.value })
  if (parts.unit === 'day') return t('admin.toolMarket.relative.days', { n: parts.value })
  return formatTimestamp(Number(ts), 'MM-DD')
}

const statusVariant = (status: string): 'success' | 'warning' | 'danger' | 'neutral' | 'info' => {
  if (status === 'approved' || status === 'installed') return 'success'
  if (status === 'rejected') return 'danger'
  if (status === 'stale') return 'warning'
  return 'neutral'
}

const riskLabels = (hints: Record<string, unknown>): string[] => {
  const labels: string[] = []
  if (hints?.requires_credentials) labels.push(t('admin.toolMarket.risk.credentials'))
  if (hints?.local_execution) labels.push(t('admin.toolMarket.risk.localExecution'))
  return labels
}

const loadStats = async () => {
  stats.value = ((await getToolCatalogStats()).data || null) as CatalogStats | null
}

const loadList = async () => {
  const resp = await listToolCatalog({
    current_page: paginator.value.current_page,
    page_size: paginator.value.page_size,
    keyword: filters.keyword,
    status: filters.status,
    transport_kind: filters.transport_kind,
  })
  items.value = (resp.data?.list || []) as CatalogItem[]
  paginator.value.total_record = resp.data?.paginator?.total_record || 0
}

const load = async () => {
  loading.value = true
  try {
    await Promise.all([loadStats(), loadList()])
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolMarket.loadFailed')))
    items.value = []
  } finally {
    loading.value = false
  }
}

const { onPageChange, onPageSizeChange } = usePagination({
  page,
  pageSize,
  total: computed(() => paginator.value.total_record),
  reload: loadList,
})

// 关键词输入防抖：输入即刷新，不用点「搜索」按钮
let keywordTimer: ReturnType<typeof setTimeout> | null = null
watch(
  () => filters.keyword,
  () => {
    if (keywordTimer) clearTimeout(keywordTimer)
    keywordTimer = setTimeout(() => {
      page.value = 1
      void loadList().catch((error) => Message.error(getErrorMessage(error, t('admin.toolMarket.loadFailed'))))
    }, 300)
  },
)
onUnmounted(() => {
  if (keywordTimer) clearTimeout(keywordTimer)
})

const setStatusFilter = (status: string) => {
  if (filters.status === status) return
  filters.status = status
  page.value = 1
  void loadList().catch((error) => Message.error(getErrorMessage(error, t('admin.toolMarket.loadFailed'))))
}

const onTransportChange = () => {
  page.value = 1
  void loadList().catch((error) => Message.error(getErrorMessage(error, t('admin.toolMarket.loadFailed'))))
}

const runSync = async () => {
  syncing.value = true
  try {
    const resp = await syncToolCatalog()
    const data = resp.data || {}
    const results = Array.isArray(data.results) ? data.results : []
    const upserted = Number(
      data.upserted ?? results.reduce((sum: number, item: Record<string, unknown>) => sum + Number(item.upserted || 0), 0),
    )
    const failed = results.filter((item: Record<string, unknown>) => item.error)
    if (!results.length) {
      Message.warning(t('admin.toolMarket.syncNoSource'))
    } else if (failed.length) {
      Message.warning(
        t('admin.toolMarket.syncPartial', {
          count: upserted,
          sources: failed.map((item: Record<string, unknown>) => sourceLabel(String(item.source || ''))).join('、'),
        }),
      )
    } else {
      Message.success(t('admin.toolMarket.syncSuccess', { count: upserted }))
    }
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolMarket.loadFailed')))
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
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolMarket.statusUpdated')))
  } finally {
    acting.value = ''
  }
}

// ===================== 魔搭按需检索（MCP / Skills） =====================
const searchVisible = ref(false)
const searchKind = ref<'mcp' | 'skill' | ''>('')
const searchKeyword = ref('')
const searchLoading = ref(false)
const searchResults = ref<CatalogSearchItem[]>([])
const selectedKeys = ref<Set<string>>(new Set())
const autoPropose = ref(true)
const importing = ref(false)

const kindLabel = (kind: string) =>
  kind === 'skill' ? t('admin.toolMarket.kind.skill') : t('admin.toolMarket.kind.mcp')

const sourceLabel = (source: string) => {
  const key = `admin.toolMarket.sources.${source}`
  return source && t(key) !== key ? t(key) : source || '—'
}

const kindOptions = computed(() => [
  { value: '' as const, label: t('admin.toolMarket.modelscope.kindAll') },
  { value: 'mcp' as const, label: t('admin.toolMarket.kind.mcp') },
  { value: 'skill' as const, label: t('admin.toolMarket.kind.skill') },
])

const openSearch = () => {
  searchVisible.value = true
  if (!searchResults.value.length) searchKind.value = ''
}

const runSearch = async () => {
  const keyword = searchKeyword.value.trim()
  if (!keyword) return
  searchLoading.value = true
  try {
    const kinds: Array<'mcp' | 'skill'> = searchKind.value ? [searchKind.value] : ['mcp', 'skill']
    const responses = await Promise.all(
      kinds.map((kind) =>
        searchModelScopeTools({ kind, query: keyword, page: 1, page_size: 10 }),
      ),
    )
    searchResults.value = responses.flatMap(
      (resp) => (resp.data?.list || []) as CatalogSearchItem[],
    )
    selectedKeys.value = new Set()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolMarket.modelscope.searchFailed')))
    searchResults.value = []
  } finally {
    searchLoading.value = false
  }
}

const toggleSelect = (key: string) => {
  const next = new Set(selectedKeys.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  selectedKeys.value = next
}

const searchRiskLabels = (item: CatalogSearchItem) => {
  const labels: string[] = []
  if (item.kind === 'skill') {
    labels.push(
      item.has_scripts === true
        ? t('admin.toolMarket.modelscope.hasScripts')
        : t('admin.toolMarket.modelscope.scriptsUnknown'),
    )
  }
  if (item.risk_hints?.requires_credentials) {
    labels.push(t('admin.toolMarket.risk.credentials'))
  }
  if (item.transport_kind === 'reference') {
    labels.push(t('admin.toolMarket.modelscope.referenceOnly'))
  }
  return labels
}

const importSelected = async () => {
  const picked = searchResults.value.filter((item) => selectedKeys.value.has(item.external_id))
  if (!picked.length) {
    Message.warning(t('admin.toolMarket.modelscope.selectHint'))
    return
  }
  importing.value = true
  try {
    const resp = await importModelScopeTools({
      items: picked.map((item) => ({ ...item, source: 'modelscope' })),
      auto_propose: autoPropose.value,
    })
    Message.success(
      t('admin.toolMarket.modelscope.importSuccess', {
        count: Number(resp.data?.imported?.length || 0),
      }),
    )
    searchVisible.value = false
    selectedKeys.value = new Set()
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolMarket.modelscope.importFailed')))
  } finally {
    importing.value = false
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="tcp">
    <AdminMetricGrid>
      <AdminMetricCard
        v-for="card in metricCards"
        :key="card.key"
        :label="card.label"
        :value="card.value"
        :hint="card.hint"
      />
    </AdminMetricGrid>

    <!-- 同步状态：按来源展示，错误显式标红（旧页面读不存在的 stats.last_sync 永远为空） -->
    <section class="panel">
      <div class="panel__head">
        <div>
          <h3 class="panel__title">{{ t('admin.toolMarket.syncStatus') }}</h3>
          <p class="panel__desc">
            {{ hasEnabledSource ? t('admin.toolMarket.subtitle') : t('admin.toolMarket.syncNoSource') }}
          </p>
        </div>
        <AppButton variant="primary" :loading="syncing" @click="runSync">
          {{ t('admin.toolMarket.syncNow') }}
        </AppButton>
      </div>

      <div v-if="syncSources.length" class="sync-list">
        <div v-for="source in syncSources" :key="source.source" class="sync-row">
          <span class="sync-name">{{ sourceLabel(source.source) }}</span>
          <span class="sync-meta">
            {{ t('admin.toolMarket.itemCount', { count: formatNumber(source.item_count) }) }}
          </span>
          <span class="sync-meta">
            {{
              source.last_synced_at
                ? t('admin.toolMarket.syncedAt', { time: relativeText(source.last_synced_at) })
                : t('admin.toolMarket.neverSynced')
            }}
          </span>
          <span v-if="source.last_error" class="sync-error" :title="source.last_error">
            {{ t('admin.toolMarket.syncError') }}
          </span>
        </div>
      </div>
      <p v-else class="sync-empty">{{ t('admin.toolMarket.neverSynced') }}</p>

      <p v-if="latestSync?.error" class="sync-error-detail">{{ latestSync.error }}</p>
    </section>

    <section class="panel">
      <div class="toolbar">
        <div class="filters">
          <button
            v-for="tab in statusTabs"
            :key="tab.key || 'all'"
            type="button"
            :class="{ 'is-on': filters.status === tab.key }"
            @click="setStatusFilter(tab.key)"
          >
            {{ tab.label }}
            <span class="filter-count">{{ tab.count }}</span>
          </button>
        </div>
        <div class="toolbar__right">
          <AppButton variant="outline" @click="openSearch">
            {{ t('admin.toolMarket.modelscope.searchAction') }}
          </AppButton>
          <a-select
            v-model="filters.transport_kind"
            :placeholder="t('admin.toolMarket.filters.transportAll')"
            allow-clear
            :style="{ width: '150px' }"
            @change="onTransportChange"
          >
            <a-option v-for="opt in transportOptions" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </a-option>
          </a-select>
          <a-input
            v-model="filters.keyword"
            allow-clear
            :style="{ width: '240px' }"
            :placeholder="t('admin.toolMarket.filters.keyword')"
          />
        </div>
      </div>

      <a-spin :loading="loading" class="block">
        <div v-if="items.length" class="cat-list">
          <article v-for="item in items" :key="item.id" class="cat-card">
            <header class="cat-head">
              <div class="cat-title-line">
                <h4 class="cat-title" :title="item.title || item.name">
                  {{ item.title || item.name }}
                </h4>
                <AppTag :variant="statusVariant(item.status)">
                  {{ t(`admin.toolMarket.status.${item.status}`) }}
                </AppTag>
                <AppTag variant="neutral">
                  {{ kindLabel(item.kind) }}
                </AppTag>
                <AppTag v-if="['remote', 'package'].includes(item.transport_kind)" variant="info">
                  {{ t(`admin.toolMarket.transport.${item.transport_kind}`) }}
                </AppTag>
                <AppTag v-if="item.publisher_verified" variant="brand">
                  {{ t('admin.toolMarket.publisherVerified') }}
                </AppTag>
                <span v-if="item.version" class="cat-version">v{{ item.version }}</span>
              </div>
              <a
                v-if="item.repository_url"
                :href="item.repository_url"
                target="_blank"
                rel="noopener noreferrer"
                class="cat-link"
              >
                {{ t('admin.toolMarket.viewRepository') }} ↗
              </a>
            </header>

            <p v-if="item.description" class="cat-desc" :title="item.description">
              {{ item.description }}
            </p>

            <div class="cat-meta">
              <span>{{ sourceLabel(item.source) }}</span>
              <span v-if="item.publisher_name">{{ item.publisher_name }}</span>
              <code class="cat-external" :title="item.external_id">{{ item.external_id }}</code>
              <span v-if="item.last_seen_at" :title="formatTimestamp(item.last_seen_at)">
                {{ t('admin.toolMarket.lastSeen', { time: relativeText(item.last_seen_at) }) }}
              </span>
            </div>

            <div class="cat-actions">
              <div class="cat-risks">
                <AppTag v-for="label in riskLabels(item.risk_hints)" :key="label" variant="warning">
                  {{ label }}
                </AppTag>
              </div>
              <div class="cat-buttons">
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
              </div>
            </div>
          </article>
        </div>

        <div v-else-if="!loading" class="empty-state">
          <a-empty :description="stats?.total ? t('admin.toolMarket.noMatch') : t('admin.toolMarket.empty')" />
          <p>
            {{
              stats?.total
                ? t('admin.toolMarket.noMatchHint')
                : hasEnabledSource
                  ? t('admin.toolMarket.emptyHint')
                  : t('admin.toolMarket.syncNoSource')
            }}
          </p>
        </div>
      </a-spin>

      <div v-if="paginator.total_record > paginator.page_size" class="pager">
        <AppPagination
          :total="paginator.total_record"
          :current="paginator.current_page"
          :page-size="paginator.page_size"
          @change="onPageChange"
          @page-size-change="onPageSizeChange"
        />
      </div>
    </section>

    <AppModal
      v-model:visible="searchVisible"
      :title="t('admin.toolMarket.modelscope.dialogTitle')"
      :confirm-text="t('admin.toolMarket.modelscope.importAction')"
      :loading="importing"
      width="760"
      @confirm="importSelected"
    >
      <div class="ms-search">
        <div class="ms-search__row">
          <div class="ms-search__kinds">
            <button
              v-for="opt in kindOptions"
              :key="opt.value || 'all'"
              type="button"
              :class="{ 'is-on': searchKind === opt.value }"
              @click="searchKind = opt.value"
            >
              {{ opt.label }}
            </button>
          </div>
          <a-input
            v-model="searchKeyword"
            allow-clear
            :placeholder="t('admin.toolMarket.modelscope.placeholder')"
            @press-enter="runSearch"
          />
          <AppButton variant="primary" :loading="searchLoading" @click="runSearch">
            {{ t('admin.toolMarket.modelscope.search') }}
          </AppButton>
        </div>

        <a-spin :loading="searchLoading" class="block">
          <div v-if="searchResults.length" class="ms-results">
            <label v-for="item in searchResults" :key="item.external_id" class="ms-result">
              <a-checkbox
                :model-value="selectedKeys.has(item.external_id)"
                @change="toggleSelect(item.external_id)"
              />
              <span class="ms-result__main">
                <span class="ms-result__title">
                  {{ item.title || item.name }}
                  <AppTag variant="neutral">{{ kindLabel(item.kind) }}</AppTag>
                  <AppTag v-for="label in searchRiskLabels(item)" :key="label" variant="warning">
                    {{ label }}
                  </AppTag>
                </span>
                <span class="ms-result__desc">{{ item.description }}</span>
                <span class="ms-result__meta">
                  <template v-if="item.category">{{ item.category }}</template>
                  <template v-if="item.license"> · {{ item.license }}</template>
                  <template v-if="item.popularity">
                    · {{ formatNumber(item.popularity) }}
                  </template>
                </span>
              </span>
            </label>
          </div>
          <p v-else class="ms-empty">{{ t('admin.toolMarket.modelscope.empty') }}</p>
        </a-spin>

        <label class="ms-auto-propose">
          <a-checkbox v-model="autoPropose" />
          {{ t('admin.toolMarket.modelscope.autoPropose') }}
        </label>
      </div>
    </AppModal>
  </div>
</template>

<style scoped>
.tcp {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.panel {
  padding: 20px 22px;
  border-radius: 18px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  box-shadow: var(--aicss-shadow-card);
}
.panel__head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.panel__title {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: var(--aicss-text);
}
.panel__desc {
  max-width: 760px;
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--aicss-muted);
}

/* 同步状态 */
.sync-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 14px;
}
.sync-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--aicss-surface-2);
  font-size: 12px;
}
.sync-name {
  font-weight: 700;
  color: var(--aicss-text);
}
.sync-meta {
  color: var(--aicss-muted);
}
.sync-error {
  margin-left: auto;
  color: var(--aicss-danger);
  font-weight: 600;
}
.sync-empty {
  margin: 14px 0 0;
  font-size: 12px;
  color: var(--aicss-subtle);
}
.sync-error-detail {
  margin: 10px 0 0;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
  font-size: 11px;
  line-height: 1.5;
  word-break: break-word;
}

/* 筛选 */
.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}
.filters {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 2px;
  padding: 3px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
}
.filters button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--aicss-muted);
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color 0.15s ease,
    background 0.15s ease;
}
.filters button:hover {
  color: var(--aicss-text);
}
.filters button.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-accent-text);
}
.filter-count {
  min-width: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  color: var(--aicss-subtle);
  font-size: 10px;
  line-height: 16px;
  text-align: center;
}
.filters button.is-on .filter-count {
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}
.toolbar__right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

/* 条目卡 */
.cat-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cat-card {
  padding: 14px 16px;
  border-radius: 14px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  transition: border-color 0.15s ease;
}
.cat-card:hover {
  border-color: color-mix(in srgb, var(--aicss-accent) 38%, var(--aicss-border));
}
.cat-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.cat-title-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.cat-title {
  margin: 0;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  font-weight: 700;
  color: var(--aicss-text);
}
.cat-version {
  font-size: 11px;
  color: var(--aicss-subtle);
  font-variant-numeric: tabular-nums;
}
.cat-link {
  flex: 0 0 auto;
  font-size: 11px;
  font-weight: 600;
  color: var(--aicss-accent-text);
  text-decoration: none;
}
.cat-link:hover {
  text-decoration: underline;
}
.cat-desc {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
.cat-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-top: 8px;
  font-size: 11px;
  color: var(--aicss-subtle);
}
.cat-external {
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--aicss-surface-2);
  font-family: var(--font-mono, Consolas, Menlo, monospace);
  color: var(--aicss-muted);
}
.cat-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 10px;
}
.cat-risks {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.cat-buttons {
  display: flex;
  align-items: center;
  gap: 8px;
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 36px 0 28px;
  text-align: center;
}
.empty-state p {
  max-width: 560px;
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--aicss-subtle);
}

.pager {
  display: flex;
  justify-content: flex-end;
  padding-top: 12px;
}

@media (max-width: 900px) {
  .toolbar__right {
    width: 100%;
  }
}

/* ===================== 魔搭按需检索 ===================== */
.ms-search {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ms-search__row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.ms-search__kinds {
  display: flex;
  gap: 4px;
  padding: 3px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  flex: 0 0 auto;
}
.ms-search__kinds button {
  height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--aicss-muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.ms-search__kinds button.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-accent-text);
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.08);
}
.ms-results {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 420px;
  overflow-y: auto;
  padding: 2px;
}
.ms-result {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  cursor: pointer;
}
.ms-result:hover {
  border-color: var(--aicss-accent);
}
.ms-result__main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.ms-result__title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 13px;
  font-weight: 700;
  color: var(--aicss-text);
}
.ms-result__desc {
  font-size: 12px;
  line-height: 1.5;
  color: var(--aicss-text-2);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.ms-result__meta {
  font-size: 11px;
  color: var(--aicss-muted);
}
.ms-empty {
  padding: 28px 0;
  text-align: center;
  font-size: 12px;
  color: var(--aicss-muted);
}
.ms-auto-propose {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--aicss-text-2);
  cursor: pointer;
}
</style>
