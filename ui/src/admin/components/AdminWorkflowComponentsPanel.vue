<script setup lang="ts">
/**
 * 工作流 · 组件库面板（2026-11-27 与「工作流编排」合并为同一板块的第二个视图）。
 *
 * 展示工作流作为「可被 App / 小钰调用的确定性组件」的一面：契约（输入/输出/错误码）、
 * 近 N 天调用与成功率、待审批版本（通过后才切换组件版本）。
 * 数据与审批动作由父级 AdminWorkflowsView 统一持有（同一份 catalog 也用于编排列表的角标）。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import AppButton from '@/shared/components/AppButton.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { semanticLabel } from '@/admin/utils/semantic-labels'
import { relativeTimeLabel } from '@/admin/utils/relative-time'
import {
  contractDiffRows,
  failuresOnDay,
  maxOf,
  sparkBarPercent,
} from '@/admin/utils/workflow-component-metrics'
import { formatNaiveUtcIso } from '@/shared/utils/time-formatter'
import type {
  WorkflowComponentCatalog,
  WorkflowComponentItem,
} from '@/shared/services/admin-workflow-components'

const props = withDefaults(
  defineProps<{
    catalog?: WorkflowComponentCatalog | null
    loading?: boolean
    acting?: string
  }>(),
  { catalog: null, loading: false, acting: '' },
)

const emit = defineEmits<{
  (event: 'review', workflowId: string, versionId: string, action: 'approve' | 'reject'): void
  (event: 'refresh'): void
}>()

const { t } = useI18n()
const search = ref('')

const items = computed<WorkflowComponentItem[]>(() => props.catalog?.items || [])

const filteredItems = computed(() => {
  const keyword = search.value.trim().toLowerCase()
  if (!keyword) return items.value
  return items.value.filter((item) =>
    [item.name, item.tool_name, item.description].some((value) =>
      String(value || '').toLowerCase().includes(keyword),
    ),
  )
})

const statusVariant = (status: string): 'success' | 'neutral' | 'warning' => {
  if (status === 'published') return 'success'
  if (status === 'offline') return 'neutral'
  return 'warning'
}

/** 最近一次调用时间文案：相对时间；从未调用显示「暂无调用」。 */
const lastCalledLabel = (item: WorkflowComponentItem): string =>
  item.last_called_at
    ? t('admin.workflowComponents.lastCalled', {
        time: relativeTimeLabel(item.last_called_at, t),
      })
    : t('admin.workflowComponents.neverCalled')

/** 悬停显示最近调用的绝对时间。 */
const lastCalledTitle = (item: WorkflowComponentItem): string | undefined =>
  item.last_called_at ? formatNaiveUtcIso(item.last_called_at) : undefined

/** 趋势柱悬停文案：日期 + 调用数 + 失败数。 */
const sparkTitle = (
  index: number,
  calls: number,
  item: WorkflowComponentItem,
): string =>
  t('admin.workflowComponents.trendTooltip', {
    date: props.catalog?.trend_dates?.[index] || '',
    calls,
    failed: failuresOnDay(calls, item.daily_success[index] ?? 0),
  })
</script>

<template>
  <section class="wfcp">
    <div class="wfcp-toolbar">
      <a-input
        v-model="search"
        allow-clear
        :style="{ width: '260px' }"
        :placeholder="t('admin.workflowComponents.searchPlaceholder')"
      />
      <span class="wfcp-hint">{{ t('admin.workflowComponents.panelHint') }}</span>
      <AppButton variant="outline" :loading="loading" @click="emit('refresh')">
        {{ t('admin.workflowComponents.refresh') }}
      </AppButton>
    </div>

    <a-spin :loading="loading" class="block">
      <div v-if="filteredItems.length" class="wfcp-list">
        <article v-for="item in filteredItems" :key="item.id" class="wfcp-card">
          <header class="wfcp-head">
            <div class="wfcp-title-line">
              <h4 class="wfcp-title" :title="item.name">{{ item.name }}</h4>
              <AppTag :variant="statusVariant(item.status)">
                {{ semanticLabel('workflow_status', item.status, '—') }}
              </AppTag>
              <AppTag v-if="item.is_system" variant="warning">
                {{ t('admin.workflowComponents.systemTag') }}
              </AppTag>
              <code class="wfcp-tool">{{ item.tool_name }}</code>
            </div>
            <span class="wfcp-stats">
              {{ t('admin.workflowComponents.calls', { count: item.calls }) }}
              <i />
              {{ t('admin.workflowComponents.successRate', { rate: Math.round(item.success_rate * 100) }) }}
              <i />
              {{ t('admin.workflowComponents.avgLatency', { ms: item.avg_latency_ms }) }}
              <i />
              <span :title="lastCalledTitle(item)">{{ lastCalledLabel(item) }}</span>
            </span>
          </header>

          <p v-if="item.description" class="wfcp-desc">{{ item.description }}</p>

          <!-- 组件库独占洞察：近 N 天趋势 / 版本使用分布 / 失败构成 -->
          <div class="wfcp-insights">
            <div class="wfcp-insight-block">
              <span class="wfcp-label">{{ t('admin.workflowComponents.dailyTrend') }}</span>
              <div v-if="maxOf(item.daily_calls) > 0" class="wfcp-spark">
                <span
                  v-for="(count, index) in item.daily_calls"
                  :key="index"
                  class="wfcp-spark-bar"
                  :class="{
                    'is-fail': failuresOnDay(count, item.daily_success[index] ?? 0) > 0,
                  }"
                  :style="{ height: `${sparkBarPercent(count, maxOf(item.daily_calls))}%` }"
                  :title="sparkTitle(index, count, item)"
                />
              </div>
              <span v-else class="wfcp-muted">
                {{ t('admin.workflowComponents.noCallsInWindow') }}
              </span>
            </div>
            <div class="wfcp-insight-block">
              <div v-if="item.version_stats.length" class="wfcp-fact-row">
                <span class="wfcp-label">{{ t('admin.workflowComponents.versionUsage') }}</span>
                <span
                  v-for="stat in item.version_stats"
                  :key="stat.version"
                  class="wfcp-chip"
                >
                  {{
                    t('admin.workflowComponents.versionUsageChip', {
                      version: stat.version,
                      count: stat.calls,
                      rate: Math.round(stat.success_rate * 100),
                    })
                  }}
                </span>
              </div>
              <div v-if="item.error_stats.length" class="wfcp-fact-row">
                <span class="wfcp-label">{{ t('admin.workflowComponents.errorBreakdown') }}</span>
                <span
                  v-for="stat in item.error_stats"
                  :key="stat.error_code"
                  class="wfcp-chip is-fail"
                >
                  {{ stat.error_code }} × {{ stat.count }}
                </span>
              </div>
            </div>
          </div>

          <div class="wfcp-contract">
            <div class="wfcp-contract-col">
              <span class="wfcp-label">{{ t('admin.workflowComponents.inputs') }}</span>
              <div class="wfcp-tags">
                <AppTag
                  v-for="field in item.contract.inputs"
                  :key="`in-${field.name}`"
                  variant="info"
                >
                  {{ field.name }}:{{ field.type }}{{ field.required ? '*' : '' }}
                </AppTag>
                <span v-if="!item.contract.inputs.length" class="wfcp-muted">
                  {{ t('admin.workflowComponents.noInputs') }}
                </span>
              </div>
            </div>
            <div class="wfcp-contract-col">
              <span class="wfcp-label">{{ t('admin.workflowComponents.outputs') }}</span>
              <div class="wfcp-tags">
                <AppTag
                  v-for="field in item.contract.outputs"
                  :key="`out-${field.name}`"
                  variant="neutral"
                >
                  {{ field.name }}:{{ field.type }}
                </AppTag>
                <span v-if="!item.contract.outputs.length" class="wfcp-muted">
                  {{ t('admin.workflowComponents.noOutputs') }}
                </span>
              </div>
            </div>
          </div>

          <div v-if="item.contract.error_codes.length" class="wfcp-errors">
            <span class="wfcp-label">{{ t('admin.workflowComponents.errorCodes') }}</span>
            <code v-for="code in item.contract.error_codes" :key="code">{{ code }}</code>
          </div>

          <!-- 版本历史：当前线上版本、待审/已驳回版本一眼可见 -->
          <div v-if="item.versions.length" class="wfcp-versions">
            <span class="wfcp-label">{{ t('admin.workflowComponents.versionHistory') }}</span>
            <span
              v-for="version in item.versions"
              :key="version.id"
              class="wfcp-version-chip"
              :class="{
                'is-current': version.is_current_published,
                'is-pending':
                  !version.is_current_published && version.review_status === 'pending',
                'is-rejected': version.review_status === 'rejected',
              }"
              :title="version.summary"
            >
              v{{ version.version }}
              <em v-if="version.is_current_published">
                {{ t('admin.workflowComponents.versionCurrent') }}
              </em>
              <em v-else-if="version.review_status === 'pending'">
                {{ t('admin.workflowComponents.versionPending') }}
              </em>
              <em v-else-if="version.review_status === 'rejected'">
                {{ t('admin.workflowComponents.versionRejected') }}
              </em>
            </span>
          </div>

          <div v-if="item.pending_versions.length" class="wfcp-pending">
            <span class="wfcp-pending-title">{{ t('admin.workflowComponents.pendingTitle') }}</span>
            <div
              v-for="version in item.pending_versions"
              :key="version.id"
              class="wfcp-pending-row"
            >
              <span class="wfcp-version">v{{ version.version }}</span>
              <span class="wfcp-summary" :title="version.summary">{{ version.summary || '—' }}</span>
              <AppButton
                size="mini"
                :loading="acting === `approve:${version.id}`"
                @click="emit('review', item.id, version.id, 'approve')"
              >
                {{ t('admin.workflowComponents.approve') }}
              </AppButton>
              <AppButton
                size="mini"
                variant="text"
                status="danger"
                :loading="acting === `reject:${version.id}`"
                @click="emit('review', item.id, version.id, 'reject')"
              >
                {{ t('admin.workflowComponents.reject') }}
              </AppButton>
              <!-- 契约变更：App 绑定新版本前最需要看的信息 -->
              <div
                v-if="contractDiffRows(version.contract_diff).length"
                class="wfcp-diff"
              >
                <span class="wfcp-label">
                  {{ t('admin.workflowComponents.contractDiffTitle') }}
                </span>
                <span
                  v-for="row in contractDiffRows(version.contract_diff)"
                  :key="`${row.kind}-${row.direction}-${row.name}`"
                  class="wfcp-diff-chip"
                  :class="`is-${row.kind}`"
                >
                  {{ row.kind === 'added' ? '+' : '−' }}{{ row.name }}
                  <em>
                    {{
                      row.direction === 'input'
                        ? t('admin.workflowComponents.inputShort')
                        : t('admin.workflowComponents.outputShort')
                    }}
                  </em>
                </span>
              </div>
            </div>
          </div>
        </article>
      </div>

      <div v-else class="wfcp-empty">
        <a-empty
          :description="
            search
              ? t('admin.workflowComponents.emptyFiltered')
              : t('admin.workflowComponents.emptyTitle')
          "
        />
        <p v-if="!search">{{ t('admin.workflowComponents.emptyHint') }}</p>
      </div>
    </a-spin>
  </section>
</template>

<style scoped>
.wfcp {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.wfcp-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.wfcp-hint {
  margin-left: auto;
  font-size: 11px;
  color: var(--aicss-subtle);
}
.wfcp-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.wfcp-card {
  padding: 16px 18px;
  border-radius: 16px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  box-shadow: var(--aicss-shadow-card);
}
.wfcp-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}
.wfcp-title-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.wfcp-title {
  margin: 0;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  font-weight: 700;
  color: var(--aicss-text);
}
.wfcp-tool {
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--aicss-surface-2);
  font-family: var(--font-mono, Consolas, Menlo, monospace);
  font-size: 11px;
  color: var(--aicss-muted);
}
.wfcp-stats {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  color: var(--aicss-muted);
  font-variant-numeric: tabular-nums;
}
.wfcp-stats i {
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: var(--aicss-subtle);
}
.wfcp-desc {
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
.wfcp-insights {
  display: grid;
  grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr);
  gap: 10px;
  margin-top: 10px;
}
.wfcp-insight-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--aicss-surface-2);
}
.wfcp-spark {
  display: flex;
  align-items: flex-end;
  gap: 2px;
  height: 42px;
}
.wfcp-spark-bar {
  flex: 1;
  min-width: 2px;
  border-radius: 2px 2px 0 0;
  background: var(--aicss-accent);
  opacity: 0.75;
}
.wfcp-spark-bar.is-fail {
  background: var(--aicss-warning);
  opacity: 0.9;
}
.wfcp-fact-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}
.wfcp-chip {
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--aicss-surface);
  font-size: 10px;
  color: var(--aicss-muted);
  font-variant-numeric: tabular-nums;
}
.wfcp-chip.is-fail {
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
}
.wfcp-versions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
}
.wfcp-version-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 1px 7px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  font-size: 10px;
  color: var(--aicss-muted);
  font-variant-numeric: tabular-nums;
}
.wfcp-version-chip em {
  font-style: normal;
  font-size: 9px;
  color: var(--aicss-subtle);
}
.wfcp-version-chip.is-current {
  border-color: var(--aicss-success);
  color: var(--aicss-success);
}
.wfcp-version-chip.is-pending {
  border-color: var(--aicss-warning);
  color: var(--aicss-warning);
}
.wfcp-version-chip.is-rejected {
  border-color: var(--aicss-danger);
  color: var(--aicss-danger);
  opacity: 0.8;
}
.wfcp-diff {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  width: 100%;
  padding-top: 2px;
}
.wfcp-diff-chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 6px;
  border-radius: 6px;
  font-family: var(--font-mono, Consolas, Menlo, monospace);
  font-size: 10px;
}
.wfcp-diff-chip em {
  font-family: inherit;
  font-style: normal;
  font-size: 9px;
  color: var(--aicss-subtle);
}
.wfcp-diff-chip.is-added {
  background: var(--aicss-success-soft);
  color: var(--aicss-success);
}
.wfcp-diff-chip.is-removed {
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
}
.wfcp-contract {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 10px;
}
.wfcp-contract-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--aicss-surface-2);
}
.wfcp-label {
  font-size: 10px;
  font-weight: 700;
  color: var(--aicss-muted);
}
.wfcp-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.wfcp-muted {
  font-size: 11px;
  color: var(--aicss-subtle);
}
.wfcp-errors {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
}
.wfcp-errors code {
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--aicss-danger-soft);
  font-family: var(--font-mono, Consolas, Menlo, monospace);
  font-size: 11px;
  color: var(--aicss-danger);
}
.wfcp-pending {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--aicss-warning-soft);
}
.wfcp-pending-title {
  font-size: 11px;
  font-weight: 700;
  color: var(--aicss-warning);
}
.wfcp-pending-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 11px;
}
.wfcp-version {
  font-weight: 700;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.wfcp-summary {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aicss-text-2);
}
.wfcp-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 40px 0 32px;
  text-align: center;
}
.wfcp-empty p {
  margin: 0;
  font-size: 12px;
  color: var(--aicss-subtle);
}

@media (max-width: 900px) {
  .wfcp-contract {
    grid-template-columns: minmax(0, 1fr);
  }
  .wfcp-insights {
    grid-template-columns: minmax(0, 1fr);
  }
  .wfcp-hint {
    display: none;
  }
}
</style>
