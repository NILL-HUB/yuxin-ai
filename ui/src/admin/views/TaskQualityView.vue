<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import { formatMilliseconds } from '@/shared/utils/duration'
import { getErrorMessage } from '@/shared/utils/error'
import type {
  AdminPaginator,
  AdminTaskQualityDistributionItem,
  AdminTaskQualityEpisode,
  AdminTaskQualityOverview,
  AdminTaskQualityTrendPoint,
} from '@/admin/models/admin-quality-insight'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'
import {
  getAdminTaskQualityDistribution,
  getAdminTaskQualityOverview,
  getAdminTaskQualityTrend,
  listAdminTaskQualityEpisodes,
} from '@/admin/services/admin-quality-insight'

const { t } = useI18n()

const loading = ref(false)
const activeRange = ref('30d')
const overview = ref<AdminTaskQualityOverview | null>(null)
const trend = ref<AdminTaskQualityTrendPoint[]>([])
const distribution = ref<AdminTaskQualityDistributionItem[]>([])
const dimension = ref<'outcome' | 'attribution' | 'task_category'>('outcome')
const episodes = ref<AdminTaskQualityEpisode[]>([])
const paginator = ref<AdminPaginator>({
  total_record: 0,
  current_page: 1,
  page_size: 20,
  total_page: 1,
})

const rangeDays: Record<string, number | null> = { '7d': 7, '30d': 30, '90d': 90, all: null }
const rangeOptions = computed(() => [
  { key: '7d', label: t('admin.taskQuality.range7d') },
  { key: '30d', label: t('admin.taskQuality.range30d') },
  { key: '90d', label: t('admin.taskQuality.range90d') },
  { key: 'all', label: t('admin.taskQuality.rangeAll') },
])

const rangeParams = (): { start_at?: string; end_at?: string } => {
  const days = rangeDays[activeRange.value]
  if (days == null) return {}
  const now = Math.floor(Date.now() / 1000)
  return { start_at: String(now - days * 86400), end_at: String(now) }
}

const { page, pageSize } = paginationFromState(paginator)
const { onPageChange, onPageSizeChange } = usePagination({
  page,
  pageSize,
  total: computed(() => paginator.value.total_record),
  reload: () => loadEpisodes(),
})

const percent = (value: number) => `${(Number(value || 0) * 100).toFixed(1)}%`

const kpiCards = computed(() => {
  const data = overview.value
  if (!data) return []
  return [
    {
      key: 'total',
      label: t('admin.taskQuality.kpi.total'),
      value: String(data.total),
      hint: t('admin.taskQuality.kpiHint.total'),
    },
    {
      key: 'resolution',
      label: t('admin.taskQuality.kpi.resolution'),
      value: percent(data.resolution_rate),
      hint: t('admin.taskQuality.kpiHint.resolution'),
    },
    {
      key: 'unresolved',
      label: t('admin.taskQuality.kpi.unresolved'),
      value: percent(data.unresolved_rate),
      hint: t('admin.taskQuality.kpiHint.unresolved'),
    },
    {
      key: 'failure',
      label: t('admin.taskQuality.kpi.failure'),
      value: percent(data.failure_rate),
      hint: t('admin.taskQuality.kpiHint.failure'),
    },
    {
      key: 'negative',
      label: t('admin.taskQuality.kpi.negative'),
      value: percent(data.negative_rate),
      hint: t('admin.taskQuality.kpiHint.negative'),
    },
    {
      key: 'toolFailure',
      label: t('admin.taskQuality.kpi.toolFailure'),
      value: percent(data.tool_failure_rate),
      hint: t('admin.taskQuality.kpiHint.toolFailure'),
    },
    {
      key: 'latency',
      label: t('admin.taskQuality.kpi.latency'),
      value: formatMilliseconds(data.avg_latency_ms, t),
      hint: t('admin.taskQuality.kpiHint.latency'),
    },
    {
      key: 'avgTools',
      label: t('admin.taskQuality.kpi.avgTools'),
      value: String(data.avg_tool_calls),
      hint: t('admin.taskQuality.kpiHint.avgTools'),
    },
  ]
})

const outcomeLegend = [
  { key: 'resolved', dot: 'bg-emerald-500' },
  { key: 'unresolved', dot: 'bg-amber-500' },
  { key: 'failed', dot: 'bg-red-500' },
  { key: 'abandoned', dot: 'bg-slate-400' },
  { key: 'pending', dot: 'bg-cyan-400' },
]

const outcomeVariant = (outcome: string) => {
  if (outcome === 'resolved') return 'success'
  if (outcome === 'unresolved') return 'warning'
  if (outcome === 'failed') return 'danger'
  if (outcome === 'pending') return 'info'
  return 'neutral'
}

const outcomeLabel = (outcome: string) =>
  t(`admin.taskQuality.outcome.${outcome || 'unknown'}`)

const attributionLabel = (value: string) =>
  value ? t(`admin.taskQuality.attribution.${value}`) : '—'

const dimensionLabel = (key: string) => {
  if (dimension.value === 'outcome') return outcomeLabel(key)
  if (dimension.value === 'attribution') return attributionLabel(key)
  return key || '—'
}

const reactionLabel = (reaction: Record<string, unknown>) => {
  if (reaction?.feedback === 'negative') return t('admin.taskQuality.reaction.negative')
  if (reaction?.feedback === 'positive') return t('admin.taskQuality.reaction.positive')
  if (reaction?.correction) return t('admin.taskQuality.reaction.correction')
  if (reaction?.repeated) return t('admin.taskQuality.reaction.repeated')
  return t('admin.taskQuality.reaction.none')
}

const trendMax = computed(() => Math.max(1, ...trend.value.map((item) => item.total)))
const distributionMax = computed(() => Math.max(1, ...distribution.value.map((item) => item.value)))

const formatTime = (timestamp: number) =>
  timestamp ? new Date(timestamp * 1000).toLocaleString() : '—'

const loadOverview = async () => {
  overview.value = await getAdminTaskQualityOverview(rangeParams())
}

const loadTrend = async () => {
  trend.value = await getAdminTaskQualityTrend({ ...rangeParams(), bucket: 'day' })
}

const loadDistribution = async () => {
  distribution.value = await getAdminTaskQualityDistribution({
    dimension: dimension.value,
    ...rangeParams(),
  })
}

const loadEpisodes = async () => {
  const result = await listAdminTaskQualityEpisodes({
    ...rangeParams(),
    current_page: paginator.value.current_page,
    page_size: paginator.value.page_size,
  })
  episodes.value = result.list || []
  paginator.value = result.paginator
}

const loadAll = async () => {
  loading.value = true
  try {
    await Promise.all([loadOverview(), loadTrend(), loadDistribution(), loadEpisodes()])
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.taskQuality.loadFailed')))
  } finally {
    loading.value = false
  }
}

const handleRangeChange = (key: string) => {
  activeRange.value = key
  paginator.value.current_page = 1
  void loadAll()
}

const handleDimensionChange = () => {
  void loadDistribution()
}

onMounted(loadAll)
</script>

<template>
  <div class="flex flex-col gap-5">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold text-slate-900">{{ t('admin.taskQuality.title') }}</h1>
        <p class="mt-1 text-sm text-slate-500">{{ t('admin.taskQuality.subtitle') }}</p>
      </div>
      <div class="flex items-center gap-2">
        <span class="inline-flex items-center rounded-lg border border-slate-200 bg-white p-1 shadow-sm">
          <button
            v-for="range in rangeOptions"
            :key="range.key"
            type="button"
            class="rounded-md px-3 py-1 text-sm font-medium transition"
            :class="
              activeRange === range.key
                ? 'bg-slate-800 text-white'
                : 'text-slate-600 hover:bg-slate-50'
            "
            :aria-pressed="activeRange === range.key"
            @click="handleRangeChange(range.key)"
          >
            {{ range.label }}
          </button>
        </span>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-600 shadow-sm transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-60"
          :disabled="loading"
          @click="loadAll"
        >
          {{ t('admin.taskQuality.refresh') }}
        </button>
      </div>
    </header>

    <section class="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
      <article
        v-for="card in kpiCards"
        :key="card.key"
        class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
      >
        <p class="truncate text-sm font-medium text-slate-500">{{ card.label }}</p>
        <strong class="mt-2 block text-2xl font-semibold tracking-tight text-slate-900">
          {{ card.value }}
        </strong>
        <p class="mt-3 text-xs leading-5 text-slate-400">{{ card.hint }}</p>
      </article>
    </section>

    <section class="grid gap-4 xl:grid-cols-2">
      <article class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm">
        <header>
          <h2 class="text-base font-semibold text-slate-900">
            {{ t('admin.taskQuality.chart.trendTitle') }}
          </h2>
          <p class="mt-0.5 text-xs text-slate-400">
            {{ t('admin.taskQuality.chart.trendHint') }}
          </p>
        </header>
        <div v-if="trend.length" class="mt-4 flex flex-col gap-2">
          <div v-for="point in trend" :key="point.date" class="flex items-center gap-3">
            <span class="w-28 shrink-0 text-xs text-slate-500">{{ point.date }}</span>
            <div class="flex h-3 flex-1 overflow-hidden rounded bg-slate-100">
              <div class="bg-emerald-500" :style="{ width: `${(point.resolved / trendMax) * 100}%` }" />
              <div class="bg-amber-500" :style="{ width: `${(point.unresolved / trendMax) * 100}%` }" />
              <div class="bg-red-500" :style="{ width: `${(point.failed / trendMax) * 100}%` }" />
              <div class="bg-slate-400" :style="{ width: `${(point.abandoned / trendMax) * 100}%` }" />
              <div class="bg-cyan-400" :style="{ width: `${(point.pending / trendMax) * 100}%` }" />
            </div>
            <span class="w-10 text-right text-xs text-slate-500">{{ point.total }}</span>
          </div>
        </div>
        <p v-else class="mt-6 text-sm text-slate-400">{{ t('admin.taskQuality.chart.empty') }}</p>
        <div class="mt-4 flex flex-wrap gap-3 text-xs text-slate-500">
          <span v-for="item in outcomeLegend" :key="item.key" class="inline-flex items-center gap-1.5">
            <span class="h-2 w-2 rounded-full" :class="item.dot" />
            {{ outcomeLabel(item.key) }}
          </span>
        </div>
      </article>

      <article class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm">
        <header class="flex flex-wrap items-center justify-between gap-2">
          <h2 class="text-base font-semibold text-slate-900">
            {{ t('admin.taskQuality.chart.distributionTitle') }}
          </h2>
          <a-radio-group
            v-model="dimension"
            type="button"
            size="small"
            @change="handleDimensionChange"
          >
            <a-radio value="outcome">{{ t('admin.taskQuality.chart.dimensionOutcome') }}</a-radio>
            <a-radio value="attribution">
              {{ t('admin.taskQuality.chart.dimensionAttribution') }}
            </a-radio>
            <a-radio value="task_category">
              {{ t('admin.taskQuality.chart.dimensionCategory') }}
            </a-radio>
          </a-radio-group>
        </header>
        <div v-if="distribution.length" class="mt-4 flex flex-col gap-2">
          <div v-for="item in distribution" :key="item.key" class="flex items-center gap-3">
            <span class="w-28 shrink-0 truncate text-xs text-slate-500">
              {{ dimensionLabel(item.key) }}
            </span>
            <div class="h-3 flex-1 rounded bg-slate-100">
              <div
                class="h-3 rounded bg-slate-700"
                :style="{ width: `${(item.value / distributionMax) * 100}%` }"
              />
            </div>
            <span class="w-10 text-right text-xs text-slate-500">{{ item.value }}</span>
          </div>
        </div>
        <p v-else class="mt-6 text-sm text-slate-400">{{ t('admin.taskQuality.chart.empty') }}</p>
      </article>
    </section>

    <section class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm">
      <h2 class="text-base font-semibold text-slate-900">{{ t('admin.taskQuality.table.title') }}</h2>
      <AppTableScroll>
      <div class="mt-3 overflow-x-auto">
        <table class="w-full min-w-[960px] text-left text-sm">
          <thead class="bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <th class="px-4 py-3 font-medium">{{ t('admin.taskQuality.table.time') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.taskQuality.table.task') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.taskQuality.table.outcome') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.taskQuality.table.attribution') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.taskQuality.table.tools') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.taskQuality.table.latency') }}</th>
              <th class="px-4 py-3 font-medium">{{ t('admin.taskQuality.table.reaction') }}</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            <tr v-for="row in episodes" :key="row.id" class="hover:bg-slate-50">
              <td class="whitespace-nowrap px-4 py-3 text-xs text-slate-500">
                {{ formatTime(row.created_at) }}
              </td>
              <td class="max-w-[280px] px-4 py-3">
                <p class="truncate text-slate-800" :title="row.task_signature">
                  {{ row.task_signature || '—' }}
                </p>
                <p class="mt-0.5 text-xs text-slate-400">{{ row.task_category || '—' }}</p>
              </td>
              <td class="px-4 py-3">
                <AppTag :variant="outcomeVariant(row.outcome)">{{ outcomeLabel(row.outcome) }}</AppTag>
              </td>
              <td class="px-4 py-3 text-xs text-slate-600">
                {{ attributionLabel(row.attribution) }}
              </td>
              <td class="px-4 py-3 text-xs text-slate-600">
                {{ row.tool_calls }}（{{ row.tool_failures }}/{{ row.tool_blocked }}）
              </td>
              <td class="whitespace-nowrap px-4 py-3 text-xs text-slate-600">
                {{ formatMilliseconds(row.latency_ms, t) }}
              </td>
              <td class="px-4 py-3 text-xs text-slate-600">
                {{ reactionLabel(row.user_reaction) }}
              </td>
            </tr>
            <tr v-if="!episodes.length">
              <td colspan="7" class="px-4 py-10 text-center text-sm text-slate-400">
                {{ t('admin.taskQuality.table.empty') }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      </AppTableScroll>
      <AppPagination
        class="mt-4"
        :total="paginator.total_record"
        :current="paginator.current_page"
        :page-size="paginator.page_size"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
    </section>
  </div>
</template>
