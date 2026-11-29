<script setup lang="ts">
/**
 * 成本面板（/admin/cost-stats）。
 *
 * 设计目标（2026-11-26 重做）：让不懂技术的人也能一眼读懂——
 * - 时间范围用日期选择器 + 快捷区间，不再让用户填 Unix 时间戳；
 * - 指标卡用「大数字 + 一句人话解释」，算力过万自动缩写；
 * - 趋势用图表（柱=算力、线=请求数），并直接给出合计/均值/峰值结论；
 * - 维度用排行列表（占比条 + 请求数 + 均值），切换口径不用猜下拉含义；
 * - 颜色全部走 --aicss-* 主题 token，明暗主题随管理端主题切换。
 *
 * 口径：算力值来自每次模型调用的成本记录；时间按本地时区统计（趋势分桶由后端
 * 按 tz_offset_minutes 对齐），与计费中心一致。
 */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import VChart from 'vue-echarts'
import { use } from 'echarts/core'
import { BarChart, LineChart } from 'echarts/charts'
import { CanvasRenderer } from 'echarts/renderers'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import type { EChartsOption } from 'echarts'

import {
  getCostStatsByDimension,
  getCostStatsOverview,
  getCostStatsTimeseries,
} from '@/admin/services/admin-cost-stats'
import type {
  CostStatsByDimension,
  CostStatsOverview,
  CostStatsTimeseries,
} from '@/admin/models/admin-cost-stats'
import { getErrorMessage } from '@/shared/utils/error'
import { semanticLabel } from '@/admin/utils/semantic-labels'
import { useTheme } from '@/shared/theme'
import AdminMetricCard from '@/admin/components/AdminMetricCard.vue'
import AdminMetricGrid from '@/admin/components/AdminMetricGrid.vue'
import AdminPageHero from '@/admin/components/AdminPageHero.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import { usePagination } from '@/shared/hooks/use-pagination'
import {
  countRangeDays,
  dateRangeToUnix,
  formatBucketLabel,
  formatCompactNumber,
  formatDate,
  formatNumber,
  formatPercent,
  formatUpdatedAt,
  localTzOffsetMinutes,
  rangePresetToDates,
  summarizeTimeseries,
  type CostRangePreset,
} from '@/admin/utils/cost-stats-format'

use([BarChart, LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

/**
 * embedded：被「计费与成本」页以 Tab 形式嵌入时为 true。
 * 此时隐藏顶部 Hero（外层已有 Tab 名 与 面包屑），只保留区间筛选条，
 * 避免「调用成本 / 成本面板」两个标题叠在一起。
 */
const props = withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false })

type DimensionKey = 'user' | 'model' | 'model_tier' | 'status' | 'agent_pool' | 'source'
type Granularity = 'day' | 'hour'
type PresetKey = CostRangePreset | 'custom'

const { t, locale } = useI18n()
const { isDark } = useTheme('admin')

const DIMENSION_PAGE_SIZE = 10

const overview = ref<CostStatsOverview | null>(null)
const dimensionData = ref<CostStatsByDimension | null>(null)
const timeseriesData = ref<CostStatsTimeseries | null>(null)
const range = ref<[string, string]>(rangePresetToDates('7d'))
const activePreset = ref<PresetKey>('7d')
const dimension = ref<DimensionKey>('user')
const granularity = ref<Granularity>('day')
const loading = ref(true)
const refreshing = ref(false)
const updatedAt = ref<Date | null>(null)

const rangeParams = computed(() => dateRangeToUnix(range.value))
const rangeDays = computed(() => countRangeDays(range.value))
const rangeText = computed(() => `${range.value[0]} ~ ${range.value[1]}`)

/** 读当前管理端主题的 CSS token（图表轴/线颜色跟主题；isDark 仅用于建立重算依赖）。 */
const cssVar = (name: string, fallback: string): string => {
  if (typeof window === 'undefined') return fallback
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return value || fallback
}
const chartColors = computed(() => {
  void isDark.value
  return {
    accent: cssVar('--aicss-accent', '#2d6bff'),
    success: cssVar('--aicss-success', '#34d399'),
    muted: cssVar('--aicss-muted', '#64748b'),
    border: cssVar('--aicss-border', '#e2e8f0'),
    surface: cssVar('--aicss-surface', '#ffffff'),
    text: cssVar('--aicss-text', '#0f172a'),
  }
})

const dimensionOptions = computed<Array<{ key: DimensionKey; label: string }>>(() => [
  { key: 'user', label: t('admin.costStats.dimensionUser') },
  { key: 'model', label: t('admin.costStats.dimensionModel') },
  { key: 'model_tier', label: t('admin.costStats.dimensionModelTier') },
  { key: 'status', label: t('admin.costStats.dimensionStatus') },
  { key: 'agent_pool', label: t('admin.costStats.dimensionAgentPool') },
  { key: 'source', label: t('admin.costStats.dimensionSource') },
])

const dimensionLabel = computed(
  () => dimensionOptions.value.find((item) => item.key === dimension.value)?.label || '',
)

const presetOptions = computed<Array<{ key: CostRangePreset; label: string }>>(() => [
  { key: 'today', label: t('admin.costStats.rangeToday') },
  { key: '7d', label: t('admin.costStats.range7d') },
  { key: '30d', label: t('admin.costStats.range30d') },
  { key: 'month', label: t('admin.costStats.rangeMonth') },
])

const granularityOptions = computed<Array<{ key: Granularity; label: string }>>(() => [
  { key: 'day', label: t('admin.costStats.trendGranularityDay') },
  { key: 'hour', label: t('admin.costStats.trendGranularityHour') },
])

/** 维度值语义化：状态/来源/档位翻译成中文，模型与池名保留原值。 */
const dimensionValueLabel = (value: string) => {
  if (!value || value === 'unknown') return t('admin.costStats.unknown')
  if (dimension.value === 'status') return semanticLabel('routing_status', value, value)
  if (dimension.value === 'source') return semanticLabel('invoke_from', value, value)
  if (dimension.value === 'model_tier') return semanticLabel('model_tier', value, value)
  return value
}

const points = computed(() => timeseriesData.value?.points ?? [])
const trendSummary = computed(() => summarizeTimeseries(points.value))
const hasTrend = computed(() => points.value.length > 0)

const totalTokens = computed(
  () => (overview.value?.total_input_tokens ?? 0) + (overview.value?.total_output_tokens ?? 0),
)
const topDimensionItem = computed(() => dimensionData.value?.items?.[0] ?? null)
const avgRequestsPerDay = computed(() => {
  if (!rangeDays.value) return 0
  return Math.round((overview.value?.total_requests ?? 0) / rangeDays.value)
})

const overviewCards = computed(() => {
  const credits = overview.value?.total_credits ?? 0
  const requests = overview.value?.total_requests ?? 0
  const avgPerCall = overview.value?.avg_cost_per_request ?? 0
  const top = topDimensionItem.value
  return [
    {
      key: 'credits',
      label: t('admin.costStats.metricCredits'),
      value: formatCompactNumber(credits, locale.value),
      unit: t('admin.costStats.creditsUnit'),
      hint: t('admin.costStats.metricCreditsHint', {
        value: formatNumber(avgPerCall, locale.value),
      }),
      text: false,
    },
    {
      key: 'requests',
      label: t('admin.costStats.metricRequests'),
      value: formatCompactNumber(requests, locale.value),
      unit: '',
      hint: t('admin.costStats.metricRequestsHint', {
        value: formatNumber(avgRequestsPerDay.value, locale.value),
      }),
      text: false,
    },
    {
      key: 'tokens',
      label: t('admin.costStats.metricTokens'),
      value: formatCompactNumber(totalTokens.value, locale.value),
      unit: '',
      hint: t('admin.costStats.metricTokensHint', {
        input: formatCompactNumber(overview.value?.total_input_tokens ?? 0, locale.value),
        output: formatCompactNumber(overview.value?.total_output_tokens ?? 0, locale.value),
      }),
      text: false,
    },
    {
      key: 'top',
      label: t('admin.costStats.metricTop', { dimension: dimensionLabel.value }),
      value: top ? dimensionValueLabel(top.name) : '—',
      unit: '',
      hint: top
        ? t('admin.costStats.metricTopHint', { percent: formatPercent(top.percentage) })
        : t('admin.costStats.metricTopEmpty'),
      text: true,
    },
  ]
})

const trendChips = computed(() => {
  const summary = trendSummary.value
  const unit = t(
    granularity.value === 'day' ? 'admin.costStats.trendUnitDay' : 'admin.costStats.trendUnitHour',
  )
  const chips = [
    { key: 'total', text: t('admin.costStats.trendTotal', {
      value: formatCompactNumber(summary.totalCredits, locale.value),
    }), peak: false },
    { key: 'avg', text: t('admin.costStats.trendAvg', {
      unit,
      value: formatCompactNumber(summary.avgCredits, locale.value),
    }), peak: false },
  ]
  if (summary.peak) {
    chips.push({
      key: 'peak',
      text: t('admin.costStats.trendPeak', {
        date: formatBucketLabel(summary.peak.timestamp, granularity.value),
        value: formatCompactNumber(summary.peak.total_credits, locale.value),
      }),
      peak: true,
    })
  }
  return chips
})

const chartOption = computed<EChartsOption>(() => {
  const colors = chartColors.value
  const data = points.value
  const labels = data.map((point) => formatBucketLabel(point.timestamp, granularity.value))
  const compact = (value: number) => formatCompactNumber(value, locale.value)
  return {
    animationDuration: 500,
    grid: { top: 36, right: 16, bottom: 6, left: 6, containLabel: true },
    legend: {
      top: 0,
      right: 0,
      icon: 'roundRect',
      itemWidth: 10,
      itemHeight: 10,
      textStyle: { color: colors.muted, fontSize: 12 },
    },
    tooltip: {
      trigger: 'axis',
      backgroundColor: colors.surface,
      borderColor: colors.border,
      borderWidth: 1,
      textStyle: { color: colors.text, fontSize: 12 },
      extraCssText: 'border-radius:10px;box-shadow:none;',
      formatter: (params: unknown) => {
        const list = Array.isArray(params) ? params : [params]
        const index = Number((list[0] as { dataIndex?: number } | undefined)?.dataIndex ?? 0)
        const point = data[index]
        if (!point) return ''
        return [
          `<strong>${labels[index]}</strong>`,
          `${t('admin.costStats.legendCredits')}: ${formatNumber(point.total_credits, locale.value)}`,
          `${t('admin.costStats.legendRequests')}: ${formatNumber(point.request_count, locale.value)}`,
        ].join('<br/>')
      },
    },
    xAxis: {
      type: 'category',
      data: labels,
      axisTick: { show: false },
      axisLine: { lineStyle: { color: colors.border } },
      axisLabel: { color: colors.muted, fontSize: 11, hideOverlap: true },
    },
    yAxis: [
      {
        type: 'value',
        splitLine: { lineStyle: { color: colors.border, type: 'dashed' } },
        axisLabel: { color: colors.muted, fontSize: 11, formatter: compact },
      },
      {
        type: 'value',
        splitLine: { show: false },
        axisLabel: { color: colors.muted, fontSize: 11, formatter: compact },
      },
    ],
    series: [
      {
        name: t('admin.costStats.legendCredits'),
        type: 'bar',
        data: data.map((point) => point.total_credits),
        barMaxWidth: 26,
        itemStyle: { color: colors.accent, borderRadius: [6, 6, 0, 0] },
      },
      {
        name: t('admin.costStats.legendRequests'),
        type: 'line',
        yAxisIndex: 1,
        data: data.map((point) => point.request_count),
        smooth: true,
        symbol: 'none',
        // itemStyle 管图例色块：只设 lineStyle 时图例仍用默认色板（与折线不一致）
        itemStyle: { color: colors.success },
        lineStyle: { color: colors.success, width: 2 },
      },
    ],
  }
})

// 维度排行：后端一次返回按算力降序的 Top 100，前端分页（每页 10）。
const dimensionPage = ref(1)
const dimensionPageSize = ref(DIMENSION_PAGE_SIZE)
const dimensionTotal = computed(() => dimensionData.value?.items?.length ?? 0)
const { onPageChange: onDimensionPageChange } = usePagination({
  page: dimensionPage,
  pageSize: dimensionPageSize,
  total: dimensionTotal,
  reload: () => {},
})

const pagedRankRows = computed(() => {
  const items = dimensionData.value?.items ?? []
  const start = (dimensionPage.value - 1) * dimensionPageSize.value
  return items.slice(start, start + dimensionPageSize.value).map((item, offset) => ({
    key: `${item.name}-${start + offset}`,
    rank: start + offset + 1,
    label: dimensionValueLabel(item.name),
    credits: formatCompactNumber(item.total_credits, locale.value),
    percent: formatPercent(item.percentage),
    barWidth: `${Math.min(100, Math.max(0, item.percentage))}%`,
    requests: t('admin.costStats.rankRequests', {
      count: formatNumber(item.request_count, locale.value),
    }),
    avg: t('admin.costStats.rankAvg', { value: formatNumber(item.avg_credits, locale.value) }),
  }))
})

const updatedText = computed(() =>
  updatedAt.value
    ? t('admin.costStats.updatedAt', { time: formatUpdatedAt(updatedAt.value) })
    : '',
)

const notifyError = (error: unknown) => {
  Message.error(getErrorMessage(error, t('admin.costStats.loadFailed')))
}

const loadOverview = async () => {
  overview.value = await getCostStatsOverview(rangeParams.value)
}

const loadDimension = async () => {
  dimensionData.value = await getCostStatsByDimension({
    ...rangeParams.value,
    dimension: dimension.value,
    limit: 100,
  })
}

const loadTimeseries = async () => {
  timeseriesData.value = await getCostStatsTimeseries({
    ...rangeParams.value,
    granularity: granularity.value,
    tz_offset_minutes: localTzOffsetMinutes(),
  })
}

const loadData = async () => {
  const firstLoad = !overview.value && !timeseriesData.value
  if (firstLoad) loading.value = true
  else refreshing.value = true
  try {
    await Promise.all([loadOverview(), loadDimension(), loadTimeseries()])
    dimensionPage.value = 1
    updatedAt.value = new Date()
  } catch (error) {
    notifyError(error)
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

const applyPreset = (preset: CostRangePreset) => {
  activePreset.value = preset
  range.value = rangePresetToDates(preset)
  void loadData()
}

const onRangeChange = (
  value?: Array<string | number | Date | undefined>,
  _date?: Array<Date | undefined>,
  dateString?: Array<string | undefined>,
) => {
  // value-format=YYYY-MM-DD：优先用第三个参数（纯字符串），避免 Date/timestamp 再解析
  const fromStrings = (dateString || []).filter((item): item is string => Boolean(item))
  const dates =
    fromStrings.length === 2
      ? fromStrings
      : (value || []).map((item) => {
          if (typeof item === 'string') return item
          if (item instanceof Date) return formatDate(item)
          if (typeof item === 'number') return formatDate(new Date(item))
          return ''
        })
  const [start, end] = dates
  if (!start || !end) return
  range.value = [start, end]
  activePreset.value = 'custom'
  void loadData()
}

const switchDimension = (key: DimensionKey) => {
  if (key === dimension.value) return
  dimension.value = key
  dimensionPage.value = 1
  void loadDimension().catch(notifyError)
}

const switchGranularity = (key: Granularity) => {
  if (key === granularity.value) return
  granularity.value = key
  void loadTimeseries().catch(notifyError)
}

onMounted(() => {
  void loadData()
})
</script>

<template>
  <section class="cost-page" :aria-busy="loading">
    <!-- 未嵌入：完整 Hero（标题 + 描述 + 筛选） -->
    <AdminPageHero
      v-if="!props.embedded"
      :kicker="t('admin.costStats.kicker')"
      :title="t('admin.costStats.title')"
      :description="t('admin.costStats.description')"
    >
      <template #actions>
        <div class="range-presets" :aria-label="t('admin.costStats.rangeLabel')">
          <button
            v-for="preset in presetOptions"
            :key="preset.key"
            type="button"
            :class="{ 'is-on': activePreset === preset.key }"
            @click="applyPreset(preset.key)"
          >
            {{ preset.label }}
          </button>
        </div>
        <a-range-picker
          :model-value="range"
          value-format="YYYY-MM-DD"
          :allow-clear="false"
          :style="{ width: '240px' }"
          @change="onRangeChange"
        />
        <a-button type="primary" :loading="refreshing" @click="loadData">
          {{ t('admin.costStats.refresh') }}
        </a-button>
      </template>
    </AdminPageHero>

    <!-- 嵌入到「计费与成本」Tab 时：外层已有标题，只保留一行筛选条 -->
    <div v-else class="cost-filter-bar">
      <div class="range-presets" :aria-label="t('admin.costStats.rangeLabel')">
        <button
          v-for="preset in presetOptions"
          :key="preset.key"
          type="button"
          :class="{ 'is-on': activePreset === preset.key }"
          @click="applyPreset(preset.key)"
        >
          {{ preset.label }}
        </button>
      </div>
      <a-range-picker
        :model-value="range"
        value-format="YYYY-MM-DD"
        :allow-clear="false"
        :style="{ width: '240px' }"
        @change="onRangeChange"
      />
      <a-button type="primary" :loading="refreshing" @click="loadData">
        {{ t('admin.costStats.refresh') }}
      </a-button>
    </div>

    <p v-if="updatedText" class="cost-updated">{{ updatedText }}</p>

    <div v-if="loading" class="cost-loading">
      <a-spin />
    </div>

    <template v-else>
      <AdminMetricGrid>
        <AdminMetricCard
          v-for="card in overviewCards"
          :key="card.key"
          :label="card.label"
          :value="card.value"
          :unit="card.unit"
          :hint="card.hint"
          :text="card.text"
        />
      </AdminMetricGrid>

      <section class="panel">
        <div class="panel__head">
          <div>
            <h3 class="panel__title">{{ t('admin.costStats.trendTitle') }}</h3>
            <p class="panel__desc">{{ t('admin.costStats.trendDesc') }}</p>
          </div>
          <div class="segmented">
            <button
              v-for="item in granularityOptions"
              :key="item.key"
              type="button"
              :class="{ 'is-on': granularity === item.key }"
              @click="switchGranularity(item.key)"
            >
              {{ item.label }}
            </button>
          </div>
        </div>

        <div v-if="hasTrend" class="trend-summary">
          <span
            v-for="chip in trendChips"
            :key="chip.key"
            class="trend-chip"
            :class="{ 'is-peak': chip.peak }"
          >
            {{ chip.text }}
          </span>
        </div>

        <div v-if="hasTrend" class="trend-chart">
          <v-chart
            :init-options="{ renderer: 'canvas' }"
            :option="chartOption"
            :autoresize="true"
            class="trend-chart__canvas"
          />
        </div>
        <div v-else class="empty-state">
          <a-empty :description="t('admin.costStats.noData')" />
          <p>{{ t('admin.costStats.noDataHint') }}</p>
        </div>
      </section>

      <section class="panel">
        <div class="panel__head">
          <div>
            <h3 class="panel__title">{{ t('admin.costStats.dimensionTitle') }}</h3>
            <p class="panel__desc">{{ t('admin.costStats.dimensionDesc') }}</p>
          </div>
          <span class="range-text">{{ rangeText }}</span>
        </div>

        <div class="dimension-tabs">
          <button
            v-for="item in dimensionOptions"
            :key="item.key"
            type="button"
            :class="{ 'is-on': dimension === item.key }"
            @click="switchDimension(item.key)"
          >
            {{ item.label }}
          </button>
        </div>

        <ol v-if="pagedRankRows.length" class="rank-list">
          <li
            v-for="row in pagedRankRows"
            :key="row.key"
            class="rank-row"
            :class="{ 'is-top': row.rank <= 3 }"
          >
            <span class="rank-index">{{ row.rank }}</span>
            <div class="rank-main">
              <div class="rank-line">
                <span class="rank-name" :title="row.label">{{ row.label }}</span>
                <span class="rank-credits">
                  {{ row.credits }}<small>{{ t('admin.costStats.creditsUnit') }}</small>
                </span>
              </div>
              <div class="rank-bar"><i :style="{ width: row.barWidth }" /></div>
              <div class="rank-meta">
                <span>{{ row.requests }}</span>
                <span>{{ row.avg }}</span>
                <span>{{ t('admin.costStats.metricTopHint', { percent: row.percent }) }}</span>
              </div>
            </div>
          </li>
        </ol>
        <div v-else class="empty-state">
          <a-empty :description="t('admin.costStats.noData')" />
          <p>{{ t('admin.costStats.noDataHint') }}</p>
        </div>

        <div v-if="dimensionTotal > dimensionPageSize" class="rank-pager">
          <AppPagination
            :current="dimensionPage"
            :page-size="dimensionPageSize"
            :total="dimensionTotal"
            :show-page-size="false"
            @change="onDimensionPageChange"
          />
        </div>
      </section>

      <p class="cost-footnote">{{ t('admin.costStats.footnote') }}</p>
    </template>
  </section>
</template>

<style scoped>
.cost-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  color: var(--aicss-text);
}

.range-presets,
.segmented {
  display: inline-flex;
  gap: 2px;
  padding: 3px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
}
.range-presets button,
.segmented button {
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
.range-presets button:hover,
.segmented button:hover {
  color: var(--aicss-text);
}
.range-presets button.is-on,
.segmented button.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-accent-text);
}

.cost-updated {
  margin: -6px 0 0;
  text-align: right;
  font-size: 11px;
  color: var(--aicss-subtle);
}

.cost-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 80px 0;
}

/* 面板 */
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
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--aicss-muted);
}
.range-text {
  font-size: 11px;
  color: var(--aicss-subtle);
  font-variant-numeric: tabular-nums;
}

.trend-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 14px 0 2px;
}
.trend-chip {
  padding: 4px 10px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  color: var(--aicss-text-2);
  font-size: 12px;
}
.trend-chip.is-peak {
  background: var(--aicss-warning-soft);
  color: var(--aicss-warning);
}
.trend-chart {
  height: 320px;
  margin-top: 6px;
}
.trend-chart__canvas {
  height: 100%;
  width: 100%;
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
  margin: 0;
  font-size: 12px;
  color: var(--aicss-subtle);
}

/* 维度排行 */
.dimension-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 14px;
}
.dimension-tabs button {
  height: 30px;
  padding: 0 14px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  color: var(--aicss-muted);
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color 0.15s ease,
    border-color 0.15s ease,
    background 0.15s ease;
}
.dimension-tabs button:hover {
  color: var(--aicss-text);
  border-color: color-mix(in srgb, var(--aicss-accent) 40%, var(--aicss-border));
}
.dimension-tabs button.is-on {
  background: var(--aicss-accent-soft);
  border-color: transparent;
  color: var(--aicss-accent-text);
}

.rank-list {
  list-style: none;
  margin: 12px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.rank-row {
  display: flex;
  gap: 12px;
  padding: 10px 8px;
  border-radius: 12px;
}
.rank-row:hover {
  background: var(--aicss-surface-2);
}
.rank-index {
  flex: 0 0 auto;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border-radius: 8px;
  background: var(--aicss-surface-2);
  color: var(--aicss-muted);
  font-size: 12px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.rank-row.is-top .rank-index {
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}
.rank-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.rank-line {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}
.rank-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
  color: var(--aicss-text);
}
.rank-credits {
  flex: 0 0 auto;
  font-size: 13px;
  font-weight: 700;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.rank-credits small {
  margin-left: 4px;
  font-size: 11px;
  font-weight: 500;
  color: var(--aicss-subtle);
}
.rank-bar {
  height: 6px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  overflow: hidden;
}
.rank-bar i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: linear-gradient(
    90deg,
    var(--aicss-accent),
    color-mix(in srgb, var(--aicss-accent) 55%, var(--aicss-surface))
  );
}
.rank-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 11px;
  color: var(--aicss-muted);
}
.rank-pager {
  display: flex;
  justify-content: flex-end;
  padding-top: 12px;
}

.cost-footnote {
  margin: 0;
  font-size: 11px;
  line-height: 1.6;
  color: var(--aicss-subtle);
}
.cost-filter-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 14px;
  border: 1px solid var(--aicss-border);
  border-radius: 12px;
  background: var(--aicss-surface);
}
</style>
