<script setup lang="ts">
/**
 * 工具目录 · 生命周期淘汰页签：阈值只读 + 预演/执行扫描 + 淘汰记录。
 *
 * 可读性设计（2026-11-27 二次调整）：
 * - 扫描汇总每轮都会写一条，混在列表里会反复刷屏 → 只把「最近一次扫描」置顶成摘要卡，
 *   主列表只列真实动作记录；选「扫描汇总」筛选时再逐条看历史。
 * - 记录改成紧凑表格行（时间 / 动作 / 工具 / 变更摘要），详情点击行才展开，
 *   不再每条默认铺两列 before/after + 原始 JSON。
 * - 变更摘要用一句人话（闲置 90 天 / 成功率 42% / 连续探测失败 5 次），完整字段在展开区。
 */
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'

import AppButton from '@/shared/components/AppButton.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { usePagination } from '@/shared/hooks/use-pagination'
import { formatTimestamp } from '@/shared/utils/time-formatter'
import { formatNumber, formatPercent } from '@/admin/utils/number-format'
import { relativePartsFromSeconds } from '@/admin/utils/relative-time'
import {
  changeEntries,
  isSweepSummary,
  sweepSummaryCounts,
  type ChangeEntry,
} from '@/admin/utils/tool-market-format'
import { getErrorMessage } from '@/shared/utils/error'
import {
  getToolLifecycleConfig,
  listToolLifecycleRecords,
  triggerToolLifecycleSweep,
} from '@/admin/services/admin-tool-market'

interface LifecycleRecord {
  id: string
  action: string
  tool_id: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  created_at: number | null
}

const { t } = useI18n()

const loading = ref(true)
const sweeping = ref(false)
const allRecords = ref<LifecycleRecord[]>([])
const recordsTotal = ref(0)
const config = ref<{
  tool_lifecycle: Record<string, unknown>
  tool_catalog: Record<string, unknown>
} | null>(null)

const filters = reactive({ action: '', tool_id: '' })
const page = ref(1)
const pageSize = ref(20)
const expandedIds = ref<Set<string>>(new Set())

const actionOptions = computed(() =>
  [
    'tool_lifecycle.retired',
    'tool_lifecycle.idle_warn',
    'tool_lifecycle.instance_disabled',
    'tool_lifecycle.instance_warn',
    'tool_lifecycle.low_success_rate',
    'tool_lifecycle.sweep_summary',
  ].map((value) => ({
    value,
    label: t(`admin.toolMarket.lifecycle.actions.${value.split('.').pop()}`),
  })),
)

const THRESHOLD_KEYS = [
  'enabled',
  'catalog_stale_days',
  'max_probe_failures',
  'idle_warn_days',
  'idle_retire_days',
  'min_success_sample',
  'min_success_rate',
  'usage_warmup_days',
] as const

const thresholdEntries = computed(() => {
  const cfg = config.value?.tool_lifecycle || {}
  return THRESHOLD_KEYS.map((key) => ({ key, value: cfg[key] }))
})

/** 折叠状态下的阈值摘要：启用状态 + 闲置下架天数 + 成功率门槛。 */
const thresholdSummary = computed(() => {
  const cfg = config.value?.tool_lifecycle || {}
  return t('admin.toolMarket.lifecycle.thresholdSummary', {
    status: cfg.enabled
      ? t('admin.toolMarket.lifecycle.enabledOn')
      : t('admin.toolMarket.lifecycle.enabledOff'),
    idle: formatNumber(Number(cfg.idle_retire_days ?? 0)),
    rate: formatNumber(Number(cfg.min_success_rate ?? 0) * 100),
  })
})

const thresholdValue = (key: string, value: unknown): string => {
  if (key === 'enabled') {
    return value
      ? t('admin.toolMarket.lifecycle.enabledOn')
      : t('admin.toolMarket.lifecycle.enabledOff')
  }
  if (key === 'min_success_rate') {
    return t('admin.toolMarket.lifecycle.unitPercent', {
      value: formatNumber(Number(value ?? 0) * 100),
    })
  }
  if (key.endsWith('_days')) {
    return t('admin.toolMarket.lifecycle.unitDays', { value: formatNumber(Number(value ?? 0)) })
  }
  if (key === 'max_probe_failures') {
    return t('admin.toolMarket.lifecycle.unitTimes', { value: formatNumber(Number(value ?? 0)) })
  }
  if (key === 'min_success_sample') {
    return t('admin.toolMarket.lifecycle.unitSamples', { value: formatNumber(Number(value ?? 0)) })
  }
  return String(value ?? '—')
}

const relativeText = (ts: number | null): string => {
  const parts = relativePartsFromSeconds(ts)
  if (!parts) return '—'
  if (parts.unit === 'now') return t('admin.toolMarket.relative.now')
  if (parts.unit === 'minute') return t('admin.toolMarket.relative.minutes', { n: parts.value })
  if (parts.unit === 'hour') return t('admin.toolMarket.relative.hours', { n: parts.value })
  if (parts.unit === 'day') return t('admin.toolMarket.relative.days', { n: parts.value })
  return formatTimestamp(Number(ts), 'MM-DD')
}

const fieldLabel = (key: string): string => {
  const i18nKey = `admin.toolMarket.lifecycle.changeFields.${key}`
  const label = t(i18nKey)
  return label === i18nKey ? key : label
}

const formatChangeValue = (key: string, value: unknown): string => {
  if (key === 'enabled') {
    return value
      ? t('admin.toolMarket.lifecycle.changeValues.enabledTrue')
      : t('admin.toolMarket.lifecycle.changeValues.enabledFalse')
  }
  if (key === 'dry_run') {
    return value
      ? t('admin.toolMarket.lifecycle.changeValues.dryRunTrue')
      : t('admin.toolMarket.lifecycle.changeValues.dryRunFalse')
  }
  if (key === 'success_rate' || key === 'threshold') {
    return formatPercent(Number(value ?? 0) * 100)
  }
  if (key === 'action') {
    if (value === 'warn_only') return t('admin.toolMarket.lifecycle.changeValues.warnOnly')
    if (value === 'warn_only_user_owned') {
      return t('admin.toolMarket.lifecycle.changeValues.warnOnlyUserOwned')
    }
  }
  if (key === 'sync_status' && value === 'failed') {
    return t('admin.toolMarket.lifecycle.changeValues.syncFailed')
  }
  if (key === 'reason') {
    const match = /^(\d+)d_no_call$/.exec(String(value || ''))
    if (match) return t('admin.toolMarket.lifecycle.changeValues.noCallReason', { days: match[1] })
  }
  if (['idle_days', 'sample', 'consecutive_probe_failures'].includes(key)) {
    return formatNumber(Number(value ?? 0))
  }
  return String(value ?? '')
}

const actionLabel = (action: string): string =>
  t(`admin.toolMarket.lifecycle.actions.${String(action || '').split('.').pop()}`)

const actionVariant = (action: string): 'danger' | 'warning' | 'info' | 'neutral' => {
  if (action.endsWith('retired') || action.endsWith('disabled')) return 'danger'
  if (action.endsWith('warn') || action.endsWith('low_success_rate')) return 'warning'
  if (action.endsWith('sweep_summary')) return 'info'
  return 'neutral'
}

const recordBefore = (record: LifecycleRecord): ChangeEntry[] => changeEntries(record.before)
const recordAfter = (record: LifecycleRecord): ChangeEntry[] => changeEntries(record.after)
const isSummary = (record: LifecycleRecord): boolean => isSweepSummary(record.action)
const summaryCounts = (record: LifecycleRecord) => sweepSummaryCounts(record.after)
const summaryDryRun = (record: LifecycleRecord): boolean => Boolean(record.after?.dry_run)
const pickValue = (entries: ChangeEntry[], key: string): unknown =>
  entries.find((entry) => entry.key === key)?.value

/** 一行人话摘要：优先原因/闲置/成功率/探测失败，兜底「N 项变更」。 */
const recordSummary = (record: LifecycleRecord): string => {
  if (isSummary(record)) {
    const total = summaryCounts(record).reduce((sum, item) => sum + item.value, 0)
    const affected = t('admin.toolMarket.lifecycle.summaryAffected', { count: total })
    return summaryDryRun(record)
      ? `${affected} · ${t('admin.toolMarket.lifecycle.summaryDryRunTag')}`
      : affected
  }
  const before = recordBefore(record)
  const after = recordAfter(record)
  const reason = pickValue(after, 'reason')
  if (reason) {
    const match = /^(\d+)d_no_call$/.exec(String(reason))
    if (match) return t('admin.toolMarket.lifecycle.changeValues.noCallReason', { days: match[1] })
  }
  const idleDays = pickValue(before, 'idle_days')
  if (idleDays !== undefined) {
    return t('admin.toolMarket.lifecycle.summaryIdle', { days: formatNumber(Number(idleDays)) })
  }
  const successRate = pickValue(before, 'success_rate')
  if (successRate !== undefined) {
    return t('admin.toolMarket.lifecycle.summarySuccessRate', {
      percent: formatPercent(Number(successRate) * 100),
      sample: formatNumber(Number(pickValue(before, 'sample') ?? 0)),
    })
  }
  const failures =
    pickValue(before, 'consecutive_probe_failures') ??
    pickValue(after, 'consecutive_probe_failures')
  if (failures !== undefined) {
    return t('admin.toolMarket.lifecycle.summaryProbeFailures', {
      count: formatNumber(Number(failures)),
    })
  }
  if (pickValue(after, 'action') === 'warn_only') {
    return t('admin.toolMarket.lifecycle.summaryOnlyWarn')
  }
  return t('admin.toolMarket.lifecycle.summaryChanged', { count: before.length + after.length })
}

const summaryRecords = computed(() => allRecords.value.filter((record) => isSummary(record)))
const onlySummary = computed(() => filters.action === 'tool_lifecycle.sweep_summary')
/** 主列表默认不含扫描汇总（避免每轮扫描一条把列表刷满）。 */
const listRecords = computed(() =>
  onlySummary.value
    ? allRecords.value
    : allRecords.value.filter((record) => !isSummary(record)),
)
const latestSummary = computed(() => summaryRecords.value[0] ?? null)
const displayTotal = computed(() => listRecords.value.length)
const pagedRecords = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return listRecords.value.slice(start, start + pageSize.value)
})

const { onPageChange, onPageSizeChange } = usePagination({
  page,
  pageSize,
  total: displayTotal,
  reload: () => {},
})

const isExpanded = (id: string) => expandedIds.value.has(id)
const toggleExpanded = (id: string) => {
  const next = new Set(expandedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedIds.value = next
}

const load = async () => {
  loading.value = true
  try {
    const resp = await listToolLifecycleRecords({
      current_page: 1,
      page_size: 100,
      action: filters.action,
      tool_id: filters.tool_id,
    })
    allRecords.value = (resp.data?.list || []) as LifecycleRecord[]
    recordsTotal.value = resp.data?.paginator?.total_record || 0
    config.value = (await getToolLifecycleConfig()).data
    page.value = 1
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolMarket.lifecycle.loadFailed')))
    allRecords.value = []
  } finally {
    loading.value = false
  }
}

let keywordTimer: ReturnType<typeof setTimeout> | null = null
watch(
  () => filters.tool_id,
  () => {
    if (keywordTimer) clearTimeout(keywordTimer)
    keywordTimer = setTimeout(() => {
      void load()
    }, 300)
  },
)
onUnmounted(() => {
  if (keywordTimer) clearTimeout(keywordTimer)
})

const onActionChange = () => {
  page.value = 1
  void load()
}

const runSweep = async (dryRun: boolean) => {
  sweeping.value = true
  try {
    const resp = await triggerToolLifecycleSweep(dryRun)
    const data = resp.data || {}
    Message.success(
      t('admin.toolMarket.lifecycle.sweepDone', {
        retired: data.usage_retired?.count ?? 0,
        warned: data.usage_warned?.count ?? 0,
        instances: data.instances_disabled?.count ?? 0,
        stale: data.catalog_stale?.count ?? 0,
      }),
    )
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolMarket.lifecycle.loadFailed')))
  } finally {
    sweeping.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="tlp">
    <!-- 操作：预演/执行；执行会真实下架/禁用，必须二次确认 -->
    <section class="panel">
      <div class="panel__head">
        <div>
          <h3 class="panel__title">{{ t('admin.toolMarket.tabs.lifecycle') }}</h3>
          <p class="panel__desc">{{ t('admin.toolMarket.lifecycle.sweepHint') }}</p>
        </div>
        <router-link to="/admin/global-control-config" class="panel-link">
          {{ t('admin.toolMarket.lifecycle.editConfig') }}
        </router-link>
      </div>

      <div class="sweep-actions">
        <AppButton variant="secondary" :loading="sweeping" @click="runSweep(true)">
          {{ t('admin.toolMarket.lifecycle.dryRun') }}
        </AppButton>
        <a-popconfirm
          :title="t('admin.toolMarket.lifecycle.confirmRunTitle')"
          :content="t('admin.toolMarket.lifecycle.confirmRunContent')"
          @ok="runSweep(false)"
        >
          <AppButton variant="danger" :loading="sweeping">
            {{ t('admin.toolMarket.lifecycle.runNow') }}
          </AppButton>
        </a-popconfirm>
      </div>

      <!-- 最近一次扫描结果并入操作卡：只保留一条摘要，历史扫描记录不刷屏 -->
      <div v-if="latestSummary" class="sweep-result">
        <div class="sweep-result-head">
          <span class="sweep-result-title">{{ t('admin.toolMarket.lifecycle.latestSweep') }}</span>
          <AppTag v-if="summaryDryRun(latestSummary)" variant="info">
            {{ t('admin.toolMarket.lifecycle.summaryDryRunTag') }}
          </AppTag>
          <span class="sweep-time" :title="formatTimestamp(latestSummary.created_at)">
            {{ relativeText(latestSummary.created_at) }}
          </span>
        </div>
        <div class="summary-grid">
          <div v-for="item in summaryCounts(latestSummary)" :key="item.key" class="summary-item">
            <span class="summary-label">{{ fieldLabel(item.key) }}</span>
            <strong class="summary-value">{{ item.value }}</strong>
          </div>
        </div>
      </div>
      <p v-else class="sweep-empty">{{ t('admin.toolMarket.lifecycle.noSweepYet') }}</p>
    </section>

    <!-- 阈值：默认折叠，摘要一行（配置参考信息，不占首屏） -->
    <details class="panel threshold-panel">
      <summary class="threshold-summary-row">
        <span class="panel__title">{{ t('admin.toolMarket.lifecycle.thresholds') }}</span>
        <span class="threshold-summary">{{ thresholdSummary }}</span>
      </summary>
      <p class="panel__desc">{{ t('admin.toolMarket.lifecycle.thresholdsDesc') }}</p>
      <div class="threshold-grid">
        <div v-for="entry in thresholdEntries" :key="entry.key" class="threshold-item">
          <span class="threshold-label">{{ t(`admin.toolMarket.lifecycle.fields.${entry.key}`) }}</span>
          <strong class="threshold-value">{{ thresholdValue(entry.key, entry.value) }}</strong>
        </div>
      </div>
      <p class="threshold-hint">
        {{ t('admin.toolMarket.lifecycle.warmupHint', { days: config?.tool_lifecycle?.usage_warmup_days ?? 14 }) }}
      </p>
    </details>

    <!-- 动作记录：紧凑表格行，点击展开详情 -->
    <section class="panel">
      <div class="toolbar">
        <a-select
          v-model="filters.action"
          allow-clear
          :style="{ width: '180px' }"
          :placeholder="t('admin.toolMarket.lifecycle.filterAction')"
          @change="onActionChange"
        >
          <a-option v-for="opt in actionOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
        <a-input
          v-model="filters.tool_id"
          allow-clear
          :style="{ width: '240px' }"
          :placeholder="t('admin.toolMarket.lifecycle.filterToolId')"
        />
        <AppButton variant="outline" :loading="loading" @click="load">
          {{ t('admin.toolMarket.actions.refresh') }}
        </AppButton>
        <span class="toolbar-hint">{{ t('admin.toolMarket.lifecycle.recordsHint') }}</span>
      </div>

      <a-spin :loading="loading" class="block">
        <div v-if="pagedRecords.length" class="record-table">
          <div class="record-row is-head">
            <span>{{ t('admin.toolMarket.lifecycle.colTime') }}</span>
            <span>{{ t('admin.toolMarket.lifecycle.colAction') }}</span>
            <span>{{ t('admin.toolMarket.lifecycle.colTool') }}</span>
            <span>{{ t('admin.toolMarket.lifecycle.colSummary') }}</span>
            <span />
          </div>

          <template v-for="record in pagedRecords" :key="record.id">
            <button
              type="button"
              class="record-row"
              :class="{ 'is-open': isExpanded(record.id) }"
              :aria-expanded="isExpanded(record.id)"
              @click="toggleExpanded(record.id)"
            >
              <span class="cell-time" :title="formatTimestamp(record.created_at)">
                {{ formatTimestamp(record.created_at, 'MM-DD HH:mm') }}
              </span>
              <span class="cell-action">
                <AppTag :variant="actionVariant(record.action)">{{ actionLabel(record.action) }}</AppTag>
              </span>
              <code class="cell-tool" :title="record.tool_id">{{ record.tool_id || '—' }}</code>
              <span class="cell-summary">{{ recordSummary(record) }}</span>
              <span class="cell-chevron">›</span>
            </button>

            <div v-if="isExpanded(record.id)" class="record-detail">
              <div v-if="isSummary(record)" class="summary-grid">
                <div v-for="item in summaryCounts(record)" :key="item.key" class="summary-item">
                  <span class="summary-label">{{ fieldLabel(item.key) }}</span>
                  <strong class="summary-value">{{ item.value }}</strong>
                </div>
              </div>
              <div v-else class="change-grid">
                <div class="change-col">
                  <span class="change-col-title">{{ t('admin.toolMarket.lifecycle.changeFields.before') }}</span>
                  <div v-for="entry in recordBefore(record)" :key="`b-${entry.key}`" class="change-entry">
                    <span class="change-key">{{ fieldLabel(entry.key) }}</span>
                    <span class="change-value">{{ formatChangeValue(entry.key, entry.value) }}</span>
                  </div>
                  <span v-if="!recordBefore(record).length" class="change-empty">—</span>
                </div>
                <div class="change-col">
                  <span class="change-col-title">{{ t('admin.toolMarket.lifecycle.changeFields.after') }}</span>
                  <div v-for="entry in recordAfter(record)" :key="`a-${entry.key}`" class="change-entry">
                    <span class="change-key">{{ fieldLabel(entry.key) }}</span>
                    <span class="change-value">{{ formatChangeValue(entry.key, entry.value) }}</span>
                  </div>
                  <span v-if="!recordAfter(record).length" class="change-empty">—</span>
                </div>
              </div>
              <details class="record-raw">
                <summary>{{ t('admin.toolMarket.lifecycle.expandRaw') }}</summary>
                <pre>{{ JSON.stringify({ before: record.before, after: record.after }, null, 2) }}</pre>
              </details>
            </div>
          </template>
        </div>

        <div v-else-if="!loading" class="empty-state">
          <a-empty :description="t('admin.toolMarket.lifecycle.empty')" />
        </div>
      </a-spin>

      <div class="table-foot">
        <span v-if="recordsTotal > allRecords.length" class="limit-hint">
          {{ t('admin.toolMarket.lifecycle.limitHint') }}
        </span>
        <AppPagination
          v-if="displayTotal > pageSize"
          :total="displayTotal"
          :current="page"
          :page-size="pageSize"
          @change="onPageChange"
          @page-size-change="onPageSizeChange"
        />
      </div>
    </section>
  </div>
</template>

<style scoped>
.tlp {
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
  max-width: 820px;
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
.panel-link {
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-accent-text);
  text-decoration: none;
}
.panel-link:hover {
  text-decoration: underline;
}

.sweep-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 14px;
}
.sweep-result {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--aicss-border);
}
.sweep-result-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.sweep-result-title {
  font-size: 12px;
  font-weight: 700;
  color: var(--aicss-text);
}
.sweep-time {
  margin-left: auto;
  font-size: 11px;
  color: var(--aicss-subtle);
}
.sweep-empty {
  margin: 12px 0 0;
  font-size: 12px;
  color: var(--aicss-subtle);
}

/* 阈值（默认折叠） */
.threshold-panel {
  padding: 16px 22px;
}
.threshold-summary-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  cursor: pointer;
  list-style: none;
  user-select: none;
}
.threshold-summary-row::-webkit-details-marker {
  display: none;
}
.threshold-summary-row::before {
  content: '›';
  display: inline-block;
  color: var(--aicss-subtle);
  transition: transform 0.15s ease;
}
.threshold-panel[open] .threshold-summary-row::before {
  transform: rotate(90deg);
}
.threshold-summary {
  margin-left: auto;
  font-size: 11px;
  color: var(--aicss-subtle);
}
.threshold-panel > .panel__desc {
  margin-top: 10px;
}

/* 阈值 */
.threshold-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-top: 14px;
}
.threshold-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 12px;
  border-radius: 12px;
  background: var(--aicss-surface-2);
}
.threshold-label {
  font-size: 11px;
  color: var(--aicss-muted);
}
.threshold-value {
  font-size: 14px;
  font-weight: 700;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.threshold-hint {
  margin: 10px 0 0;
  font-size: 11px;
  color: var(--aicss-subtle);
}

/* 工具行 */
.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}
.toolbar-hint {
  margin-left: auto;
  font-size: 11px;
  color: var(--aicss-subtle);
}

/* 扫描汇总计数 */
.summary-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
  margin-top: 12px;
}
.summary-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--aicss-surface-2);
}
.summary-label {
  font-size: 10px;
  color: var(--aicss-muted);
}
.summary-value {
  font-size: 16px;
  font-weight: 700;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}

/* 紧凑记录表 */
.record-table {
  display: flex;
  flex-direction: column;
}
.record-row {
  display: grid;
  grid-template-columns: 96px 132px minmax(120px, 220px) minmax(0, 1fr) 18px;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 8px 10px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background 0.15s ease;
}
.record-row.is-head {
  cursor: default;
  padding-top: 4px;
  padding-bottom: 6px;
  font-size: 11px;
  color: var(--aicss-subtle);
}
.record-row:not(.is-head):hover {
  background: var(--aicss-surface-2);
}
.record-row.is-open {
  background: var(--aicss-surface-2);
}
.record-table > .record-row:not(.is-head) {
  border-bottom: 1px solid var(--aicss-border);
  border-radius: 0;
}
.cell-time {
  font-size: 11px;
  color: var(--aicss-muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.cell-action {
  min-width: 0;
}
.cell-tool {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--font-mono, Consolas, Menlo, monospace);
  font-size: 11px;
  color: var(--aicss-muted);
}
.cell-summary {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--aicss-text-2);
}
.cell-chevron {
  text-align: right;
  color: var(--aicss-subtle);
  transition: transform 0.15s ease;
}
.record-row.is-open .cell-chevron {
  transform: rotate(90deg);
  color: var(--aicss-accent-text);
}

.record-detail {
  padding: 10px 10px 14px;
  border-bottom: 1px solid var(--aicss-border);
}
.change-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.change-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--aicss-surface-2);
  font-size: 11px;
}
.change-col-title {
  font-weight: 700;
  color: var(--aicss-muted);
}
.change-entry {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  line-height: 1.6;
}
.change-key {
  color: var(--aicss-subtle);
}
.change-value {
  color: var(--aicss-text-2);
  word-break: break-word;
}
.change-empty {
  color: var(--aicss-subtle);
}
.record-raw {
  margin-top: 8px;
  font-size: 11px;
  color: var(--aicss-subtle);
}
.record-raw summary {
  cursor: pointer;
  user-select: none;
}
.record-raw pre {
  margin: 6px 0 0;
  padding: 10px;
  border-radius: 10px;
  background: var(--aicss-surface-2);
  overflow-x: auto;
  font-family: var(--font-mono, Consolas, Menlo, monospace);
  font-size: 11px;
  line-height: 1.5;
  color: var(--aicss-muted);
}

.empty-state {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 36px 0 28px;
}
.table-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
  padding-top: 12px;
}
.limit-hint {
  margin-right: auto;
  font-size: 11px;
  color: var(--aicss-subtle);
}

@media (max-width: 1180px) {
  .threshold-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 900px) {
  .record-row {
    grid-template-columns: 80px minmax(0, 1fr) 18px;
    row-gap: 4px;
  }
  .record-row.is-head {
    display: none;
  }
  .record-row .cell-tool {
    display: none;
  }
  .record-row .cell-summary {
    grid-column: 2 / 4;
    white-space: normal;
  }
  .change-grid,
  .summary-grid {
    grid-template-columns: minmax(0, 1fr);
  }
  .toolbar-hint {
    display: none;
  }
}
</style>
