<script setup lang="ts">
/**
 * 自进化观测（/admin/observability/agent-evolution）。
 *
 * 设计目标（2026-11-26 重做）：让「小钰自己长出 App」这件事可读——
 * - 页头先讲清流程（重复任务 → 任务签名 → 提案 → 沉淀 App → 持续进化）；
 * - 4 张指标卡回答「沉淀了多少、跑了多少样本、进化了几次、解决率如何」；
 * - 进化档案按签名列出 App、样本、调用、解决率与最近进化时间，支持筛选/搜索/分页；
 * - 解决率用进度条 + 数值双呈现；最近一次失败单独高亮，不再是埋在正文里的橙字；
 * - 时间统一按 naive UTC 解析并显示相对时间（后端返回的 ISO 无时区后缀）。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { Message } from '@arco-design/web-vue'

import AdminMetricCard from '@/admin/components/AdminMetricCard.vue'
import AdminMetricGrid from '@/admin/components/AdminMetricGrid.vue'
import AdminPageHero from '@/admin/components/AdminPageHero.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { usePagination } from '@/shared/hooks/use-pagination'
import { getErrorMessage } from '@/shared/utils/error'
import { formatNaiveUtcIso, formatTimestamp } from '@/shared/utils/time-formatter'
import {
  getAgentEvolutionOverview,
  type AgentEvolutionItem,
} from '@/shared/services/admin-agent-evolution'
import {
  getToolLifecycleConfig,
  getToolProposalStats,
  listCapabilityGaps,
  listToolLifecycleRecords,
  listToolProposals,
} from '@/admin/services/admin-tool-market'
import {
  matchesEvolutionFilter,
  matchesEvolutionQuery,
  relativeTimeParts,
  resolveRateOf,
  summarizeEvolution,
  type EvolutionFilter,
} from '@/admin/utils/agent-evolution-format'
import { formatCompactNumber, formatNumber, formatPercent } from '@/admin/utils/number-format'

const { t, locale } = useI18n()
const router = useRouter()

const PAGE_SIZE = 10

const items = ref<AgentEvolutionItem[]>([])
const loading = ref(true)
const refreshing = ref(false)
const updatedAt = ref<Date | null>(null)
const filter = ref<EvolutionFilter>('all')
const query = ref('')
const page = ref(1)
const pageSize = ref(PAGE_SIZE)

const summary = computed(() => summarizeEvolution(items.value))

const filteredItems = computed(() =>
  items.value.filter(
    (item) =>
      matchesEvolutionFilter(item, filter.value) &&
      matchesEvolutionQuery(item, query.value),
  ),
)
const filteredTotal = computed(() => filteredItems.value.length)

const { onPageChange } = usePagination({
  page,
  pageSize,
  total: filteredTotal,
  reload: () => {},
})

watch([filter, query], () => {
  page.value = 1
})

/** naive UTC ISO → 相对时间文案；超过 30 天回落为日期。 */
const timeLabel = (iso: string | null | undefined): string => {
  const parts = relativeTimeParts(iso)
  if (!parts) return ''
  if (parts.unit === 'now') return t('admin.agentEvolution.timeJustNow')
  if (parts.unit === 'minute') return t('admin.agentEvolution.timeMinutes', { n: parts.value })
  if (parts.unit === 'hour') return t('admin.agentEvolution.timeHours', { n: parts.value })
  if (parts.unit === 'day') return t('admin.agentEvolution.timeDays', { n: parts.value })
  return formatNaiveUtcIso(iso).slice(5, 16)
}

const fullTimeLabel = (iso: string | null | undefined): string =>
  formatNaiveUtcIso(iso) || '—'

const cards = computed(() => {
  const current = summary.value
  return [
    {
      key: 'managed',
      label: t('admin.agentEvolution.metricManaged'),
      value: formatCompactNumber(current.managed, locale.value),
      hint: t('admin.agentEvolution.metricManagedHint', {
        published: formatNumber(current.published, locale.value),
      }),
    },
    {
      key: 'episodes',
      label: t('admin.agentEvolution.metricEpisodes'),
      value: formatCompactNumber(current.episodes, locale.value),
      hint: t('admin.agentEvolution.metricEpisodesHint', {
        signatures: formatNumber(current.managed, locale.value),
      }),
    },
    {
      key: 'evolutions',
      label: t('admin.agentEvolution.metricEvolutions'),
      value: formatCompactNumber(current.evolutions, locale.value),
      hint: current.latestEvolvedAt
        ? t('admin.agentEvolution.metricEvolutionsHint', {
            time: timeLabel(current.latestEvolvedAt),
          })
        : t('admin.agentEvolution.metricEvolutionsNever'),
    },
    {
      key: 'rate',
      label: t('admin.agentEvolution.metricResolveRate'),
      value:
        current.resolveRate === null
          ? t('admin.agentEvolution.noRate')
          : formatPercent(current.resolveRate),
      hint: t('admin.agentEvolution.metricResolveRateHint', {
        resolved: formatNumber(current.resolved, locale.value),
        failed: formatNumber(current.failed, locale.value),
      }),
    },
  ]
})

type EvolutionTab = 'app' | 'tool'
const activeTab = ref<EvolutionTab>('app')

const toolLoading = ref(false)
const toolError = ref('')
const gaps = ref<
  Array<{
    gap_key: string
    descriptor: string
    count: number
    accounts: number
    last_seen: string | null
  }>
>([])
const toolStats = ref<{
  status_distribution?: Record<string, number>
  tier_distribution?: Record<string, number>
} | null>(null)
const toolProposalItems = ref<
  Array<{
    id: string
    gap_key: string
    gap_descriptor: string
    approval_tier: string
    status: string
    created_at: number | null
  }>
>([])
const lifecycleItems = ref<
  Array<{ id: string; action: string; tool_id: string; created_at: number | null }>
>([])
const lifecycleRetiredTotal = ref(0)
const lifecycleConfig = ref<Record<string, unknown> | null>(null)

const toolProposalTotal = computed(() => {
  const dist = toolStats.value?.status_distribution || {}
  return Object.values(dist).reduce((sum, value) => sum + Number(value || 0), 0)
})
const toolPending = computed(() =>
  Number(toolStats.value?.status_distribution?.pending || 0),
)
const toolObserving = computed(() =>
  Number(toolStats.value?.status_distribution?.approved || 0),
)

const toolCards = computed(() => [
  {
    key: 'gaps',
    label: t('admin.agentEvolution.toolCards.gaps'),
    value: formatNumber(gaps.value.length, locale.value),
    hint: t('admin.agentEvolution.toolCards.gapsHint'),
  },
  {
    key: 'toolProposals',
    label: t('admin.agentEvolution.toolCards.proposals'),
    value: formatNumber(toolPending.value, locale.value),
    hint: t('admin.agentEvolution.toolCards.proposalsHint'),
  },
  {
    key: 'observing',
    label: t('admin.agentEvolution.toolCards.observing'),
    value: formatNumber(toolObserving.value, locale.value),
    hint: t('admin.agentEvolution.toolCards.observingHint'),
  },
  {
    key: 'retired',
    label: t('admin.agentEvolution.toolCards.retired'),
    value: formatNumber(lifecycleRetiredTotal.value, locale.value),
    hint: t('admin.agentEvolution.toolCards.retiredHint'),
  },
])

const allCards = computed(() => [...cards.value, ...toolCards.value])

const proposalStatusLabel = (status: string) =>
  t(`admin.toolMarket.proposal.status.${status}`)
const proposalTierLabel = (tier: string) =>
  t(`admin.toolMarket.proposal.tier.${tier}`)
const lifecycleActionLabel = (action: string) =>
  t(
    `admin.agentEvolution.lifecycleActions.${String(action).replace(
      /^tool_lifecycle\./,
      '',
    )}`,
  )
const proposalStatusVariant = (status: string) => {
  if (status === 'applied') return 'success'
  if (
    status === 'rejected' ||
    status === 'rolled_back' ||
    status === 'denied_duplicate'
  ) {
    return 'danger'
  }
  if (status === 'pending') return 'warning'
  return 'info'
}

const lifecycleConfigText = computed(() => {
  const cfg = lifecycleConfig.value || {}
  if (!Object.keys(cfg).length) return ''
  return [
    t('admin.agentEvolution.lifecycleConfig.warmup', {
      days: cfg.usage_warmup_days ?? '—',
    }),
    t('admin.agentEvolution.lifecycleConfig.idleWarn', {
      days: cfg.idle_warn_days ?? '—',
    }),
    t('admin.agentEvolution.lifecycleConfig.idleRetire', {
      days: cfg.idle_retire_days ?? '—',
    }),
    t('admin.agentEvolution.lifecycleConfig.minSample', {
      count: cfg.min_success_sample ?? '—',
    }),
    t('admin.agentEvolution.lifecycleConfig.minRate', {
      rate: formatPercent(Number(cfg.min_success_rate || 0)),
    }),
    cfg.sweep_dry_run ? t('admin.agentEvolution.lifecycleConfig.dryRun') : '',
  ]
    .filter(Boolean)
    .join(' · ')
})

const filterOptions = computed(() => {
  const all = items.value
  return [
    { key: 'all' as const, label: t('admin.agentEvolution.filterAll'), count: all.length },
    {
      key: 'published' as const,
      label: t('admin.agentEvolution.filterPublished'),
      count: all.filter((item) => matchesEvolutionFilter(item, 'published')).length,
    },
    {
      key: 'draft' as const,
      label: t('admin.agentEvolution.filterDraft'),
      count: all.filter((item) => matchesEvolutionFilter(item, 'draft')).length,
    },
    {
      key: 'error' as const,
      label: t('admin.agentEvolution.filterError'),
      count: all.filter((item) => matchesEvolutionFilter(item, 'error')).length,
    },
  ]
})

const rows = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filteredItems.value.slice(start, start + pageSize.value).map((item) => {
    const rate = resolveRateOf(item.resolved, item.failed)
    const hasApp = Boolean(item.app_id)
    return {
      item,
      title: item.app_name || item.signature,
      statusText:
        item.status === 'published'
          ? t('admin.agentEvolution.statusPublished')
          : hasApp
            ? t('admin.agentEvolution.statusDraft')
            : t('admin.agentEvolution.statusPending'),
      statusVariant: (item.status === 'published'
        ? 'success'
        : hasApp
          ? 'neutral'
          : 'warning') as 'success' | 'neutral' | 'warning',
      categoryText: item.category || t('admin.agentEvolution.categoryFallback'),
      samples: formatNumber(item.sample_count, locale.value),
      evolutions: formatNumber(item.evolution_count, locale.value),
      usage: formatNumber(item.used_episodes, locale.value),
      rateText:
        rate === null ? t('admin.agentEvolution.noRate') : formatPercent(rate),
      rateWidth: `${Math.min(100, Math.max(0, rate ?? 0))}%`,
      resolvedText: t('admin.agentEvolution.resolvedFailed', {
        resolved: formatNumber(item.resolved, locale.value),
        failed: formatNumber(item.failed, locale.value),
      }),
      evolvedText: item.last_evolved_at
        ? timeLabel(item.last_evolved_at)
        : t('admin.agentEvolution.neverEvolved'),
      evolvedFull: fullTimeLabel(item.last_evolved_at),
    }
  })
})

const updatedText = computed(() => {
  if (!updatedAt.value) return ''
  const pad = (value: number) => String(value).padStart(2, '0')
  return t('admin.agentEvolution.updatedAt', {
    time: `${pad(updatedAt.value.getHours())}:${pad(updatedAt.value.getMinutes())}`,
  })
})

const emptyState = computed(() => {
  if (items.value.length === 0) {
    return {
      title: t('admin.agentEvolution.emptyTitle'),
      hint: t('admin.agentEvolution.emptyHint'),
    }
  }
  return {
    title: t('admin.agentEvolution.noMatchTitle'),
    hint: t('admin.agentEvolution.noMatchHint'),
  }
})

const load = async (mode: 'initial' | 'refresh' = 'initial') => {
  if (mode === 'initial') loading.value = true
  else refreshing.value = true
  try {
    const resp = await getAgentEvolutionOverview(100)
    items.value = resp.data?.items || []
    updatedAt.value = new Date()
    page.value = 1
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.agentEvolution.loadFailed')))
  } finally {
    loading.value = false
    refreshing.value = false
  }
}

const openAnalysis = (item: AgentEvolutionItem) => {
  if (!item.app_id) return
  void router.push(`/admin/apps/${item.app_id}/analysis`)
}

const loadTools = async () => {
  toolLoading.value = true
  toolError.value = ''
  const [
    gapResult,
    statsResult,
    proposalResult,
    lifecycleResult,
    retiredResult,
    configResult,
  ] = await Promise.allSettled([
    listCapabilityGaps({ days: 14, min_count: 1, limit: 20 }),
    getToolProposalStats(),
    listToolProposals({ current_page: 1, page_size: 10 }),
    listToolLifecycleRecords({ current_page: 1, page_size: 10 }),
    listToolLifecycleRecords({
      action: 'tool_lifecycle.retired',
      current_page: 1,
      page_size: 1,
    }),
    getToolLifecycleConfig(),
  ])
  const dataOf = (result: PromiseSettledResult<unknown>) =>
    result.status === 'fulfilled'
      ? ((result.value as { data?: Record<string, unknown> }).data || {})
      : null

  const gapData = dataOf(gapResult)
  gaps.value = (gapData?.list as typeof gaps.value) || []
  const statsData = dataOf(statsResult)
  toolStats.value = (statsData as typeof toolStats.value) || null
  const proposalData = dataOf(proposalResult)
  toolProposalItems.value =
    (proposalData?.list as typeof toolProposalItems.value) || []
  const lifecycleData = dataOf(lifecycleResult)
  lifecycleItems.value =
    (lifecycleData?.list as typeof lifecycleItems.value) || []
  const retiredData = dataOf(retiredResult)
  lifecycleRetiredTotal.value = Number(
    (retiredData?.paginator as { total_record?: number } | undefined)
      ?.total_record || 0,
  )
  const configData = dataOf(configResult)
  lifecycleConfig.value =
    (configData?.tool_lifecycle as Record<string, unknown>) || null

  if (
    gapResult.status === 'rejected' ||
    statsResult.status === 'rejected' ||
    proposalResult.status === 'rejected' ||
    lifecycleResult.status === 'rejected'
  ) {
    toolError.value = t('admin.agentEvolution.toolSection.loadFailed')
  }
  toolLoading.value = false
}

onMounted(() => {
  void load()
  void loadTools()
})
</script>

<template>
  <section class="evo-page" :aria-busy="loading">
    <AdminPageHero
      :kicker="t('admin.agentEvolution.kicker')"
      :title="t('admin.agentEvolution.title')"
      :description="t('admin.agentEvolution.description')"
    >
      <template #actions>
        <a-button type="primary" :loading="refreshing" @click="load('refresh')">
          {{ t('admin.agentEvolution.refresh') }}
        </a-button>
      </template>
    </AdminPageHero>

    <p v-if="updatedText" class="evo-updated">{{ updatedText }}</p>

    <div v-if="loading" class="evo-loading">
      <a-spin />
    </div>

    <template v-else>
      <AdminMetricGrid>
        <AdminMetricCard
          v-for="card in allCards"
          :key="card.key"
          :label="card.label"
          :value="card.value"
          :hint="card.hint"
        />
      </AdminMetricGrid>

      <nav class="evo-tabs">
        <button
          type="button"
          :class="{ 'is-on': activeTab === 'app' }"
          @click="activeTab = 'app'"
        >
          {{ t('admin.agentEvolution.tabs.app') }}
        </button>
        <button
          type="button"
          :class="{ 'is-on': activeTab === 'tool' }"
          @click="activeTab = 'tool'"
        >
          {{ t('admin.agentEvolution.tabs.tool') }}
        </button>
      </nav>

      <template v-if="activeTab === 'app'">
      <section class="panel">
        <div class="panel__head">
          <div>
            <h3 class="panel__title">{{ t('admin.agentEvolution.listTitle') }}</h3>
            <p class="panel__desc">{{ t('admin.agentEvolution.listDesc') }}</p>
          </div>
          <span class="panel__count">
            {{ t('admin.agentEvolution.listTotal', { total: filteredTotal }) }}
          </span>
        </div>

        <div class="toolbar">
          <div class="filters">
            <button
              v-for="option in filterOptions"
              :key="option.key"
              type="button"
              :class="{ 'is-on': filter === option.key }"
              @click="filter = option.key"
            >
              {{ option.label }}
              <span class="filter-count">{{ option.count }}</span>
            </button>
          </div>
          <a-input
            v-model="query"
            class="search"
            :placeholder="t('admin.agentEvolution.searchPlaceholder')"
            allow-clear
          />
        </div>

        <ol v-if="rows.length" class="evo-list">
          <li v-for="row in rows" :key="row.item.signature" class="evo-card">
            <header class="evo-head">
              <div class="evo-title-line">
                <h4 class="evo-title" :title="row.title">{{ row.title }}</h4>
                <AppTag :variant="row.statusVariant">{{ row.statusText }}</AppTag>
                <AppTag v-if="row.item.managed" variant="brand">
                  {{ t('admin.agentEvolution.managedTag') }}
                </AppTag>
                <AppTag variant="neutral">{{ row.categoryText }}</AppTag>
              </div>
              <button
                v-if="row.item.app_id"
                type="button"
                class="evo-open"
                @click="openAnalysis(row.item)"
              >
                {{ t('admin.agentEvolution.openAnalysis') }} →
              </button>
            </header>

            <p class="evo-signature" :title="row.item.signature">{{ row.item.signature }}</p>

            <div class="evo-metrics">
              <div class="evo-metric">
                <span>{{ t('admin.agentEvolution.stats.samples') }}</span>
                <strong>{{ row.samples }}</strong>
              </div>
              <div class="evo-metric">
                <span>{{ t('admin.agentEvolution.stats.evolutions') }}</span>
                <strong>{{ row.evolutions }}</strong>
              </div>
              <div class="evo-metric">
                <span>{{ t('admin.agentEvolution.stats.used') }}</span>
                <strong>{{ row.usage }}</strong>
              </div>
              <div class="evo-metric is-rate">
                <span>{{ t('admin.agentEvolution.metricResolveRate') }}</span>
                <strong>{{ row.rateText }}</strong>
                <div class="evo-bar"><i :style="{ width: row.rateWidth }" /></div>
              </div>
            </div>

            <div class="evo-foot">
              <span :title="row.evolvedFull">
                {{ t('admin.agentEvolution.lastEvolved') }}：{{ row.evolvedText }}
              </span>
              <span>{{ row.resolvedText }}</span>
            </div>

            <div v-if="row.item.last_error" class="evo-error">
              <strong>{{ t('admin.agentEvolution.errorLabel') }}</strong>
              <span>{{ row.item.last_error }}</span>
            </div>
            <p v-else-if="!row.item.app_id" class="evo-missing">
              {{ t('admin.agentEvolution.appMissing') }}
            </p>
          </li>
        </ol>

        <div v-else class="empty-state">
          <a-empty :description="emptyState.title" />
          <p>{{ emptyState.hint }}</p>
        </div>

        <div v-if="filteredTotal > pageSize" class="evo-pager">
          <AppPagination
            :current="page"
            :page-size="pageSize"
            :total="filteredTotal"
            :show-page-size="false"
            @change="onPageChange"
          />
        </div>
      </section>
      </template>

      <template v-else>
        <div v-if="toolLoading" class="evo-loading"><a-spin /></div>
        <template v-else>
          <p v-if="toolError" class="evo-tool-error">
            {{ toolError }}
            <button type="button" class="evo-link" @click="loadTools">
              {{ t('admin.agentEvolution.toolSection.retry') }}
            </button>
          </p>

          <section class="panel">
            <div class="panel__head">
              <div>
                <h3 class="panel__title">
                  {{ t('admin.agentEvolution.toolSection.gapsTitle') }}
                </h3>
                <p class="panel__desc">
                  {{ t('admin.agentEvolution.toolSection.gapsDesc') }}
                </p>
              </div>
              <span class="panel__count">{{ gaps.length }}</span>
            </div>
            <ol v-if="gaps.length" class="evo-list">
              <li v-for="gap in gaps" :key="gap.gap_key" class="evo-card">
                <header class="evo-head">
                  <div class="evo-title-line">
                    <h4 class="evo-title" :title="gap.descriptor">
                      {{ gap.descriptor || gap.gap_key }}
                    </h4>
                    <AppTag variant="warning">
                      {{ t('admin.agentEvolution.toolSection.gapCount', { count: gap.count }) }}
                    </AppTag>
                    <AppTag variant="neutral">
                      {{ t('admin.agentEvolution.toolSection.gapAccounts', { count: gap.accounts }) }}
                    </AppTag>
                  </div>
                  <span class="evo-signature">
                    {{ t('admin.agentEvolution.toolSection.lastSeen', { time: timeLabel(gap.last_seen) }) }}
                  </span>
                </header>
              </li>
            </ol>
            <div v-else class="empty-state">
              <p>{{ t('admin.agentEvolution.toolSection.gapsEmpty') }}</p>
            </div>
          </section>

          <section class="panel">
            <div class="panel__head">
              <div>
                <h3 class="panel__title">
                  {{ t('admin.agentEvolution.toolSection.proposalsTitle') }}
                </h3>
                <p class="panel__desc">
                  {{ t('admin.agentEvolution.toolSection.proposalsDesc') }}
                </p>
              </div>
              <span class="panel__count">{{ toolProposalTotal }}</span>
            </div>
            <ol v-if="toolProposalItems.length" class="evo-list">
              <li
                v-for="proposal in toolProposalItems"
                :key="proposal.id"
                class="evo-card"
              >
                <header class="evo-head">
                  <div class="evo-title-line">
                    <h4 class="evo-title" :title="proposal.gap_descriptor">
                      {{ proposal.gap_descriptor || proposal.gap_key }}
                    </h4>
                    <AppTag :variant="proposalStatusVariant(proposal.status)">
                      {{ proposalStatusLabel(proposal.status) }}
                    </AppTag>
                    <AppTag variant="neutral">
                      {{ proposalTierLabel(proposal.approval_tier) }}
                    </AppTag>
                  </div>
                  <span class="evo-signature">
                    {{ formatTimestamp(proposal.created_at) }}
                  </span>
                </header>
              </li>
            </ol>
            <div v-else class="empty-state">
              <p>{{ t('admin.agentEvolution.toolSection.proposalsEmpty') }}</p>
            </div>
          </section>

          <section class="panel">
            <div class="panel__head">
              <div>
                <h3 class="panel__title">
                  {{ t('admin.agentEvolution.toolSection.lifecycleTitle') }}
                </h3>
                <p class="panel__desc">
                  {{ t('admin.agentEvolution.toolSection.lifecycleDesc') }}
                </p>
              </div>
              <span class="panel__count">{{ lifecycleRetiredTotal }}</span>
            </div>
            <ol v-if="lifecycleItems.length" class="evo-list">
              <li
                v-for="record in lifecycleItems"
                :key="record.id"
                class="evo-card"
              >
                <header class="evo-head">
                  <div class="evo-title-line">
                    <h4 class="evo-title" :title="record.tool_id">
                      {{ record.tool_id || '—' }}
                    </h4>
                    <AppTag variant="neutral">
                      {{ lifecycleActionLabel(record.action) }}
                    </AppTag>
                  </div>
                  <span class="evo-signature">
                    {{ formatTimestamp(record.created_at) }}
                  </span>
                </header>
              </li>
            </ol>
            <div v-else class="empty-state">
              <p>{{ t('admin.agentEvolution.toolSection.lifecycleEmpty') }}</p>
            </div>
            <p v-if="lifecycleConfigText" class="evo-thresholds">
              {{ t('admin.agentEvolution.toolSection.configTitle') }}：{{ lifecycleConfigText }}
            </p>
          </section>
        </template>
      </template>

      <p class="evo-footnote">{{ t('admin.agentEvolution.footnote') }}</p>
    </template>
  </section>
</template>

<style scoped>
.evo-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  color: var(--aicss-text);
}

.evo-updated {
  margin: -6px 0 0;
  text-align: right;
  font-size: 11px;
  color: var(--aicss-subtle);
}

.evo-tabs {
  display: flex;
  gap: 8px;
  padding: 4px;
  border: 1px solid var(--aicss-border);
  border-radius: 999px;
  background: var(--aicss-bg-subtle);
  width: fit-content;
}
.evo-tabs button {
  padding: 6px 14px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--aicss-muted);
  font-size: 13px;
  cursor: pointer;
}
.evo-tabs button.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-text);
  box-shadow: var(--aicss-shadow-card);
}
.evo-tool-error {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  color: var(--aicss-danger);
  font-size: 13px;
}
.evo-link {
  border: none;
  background: transparent;
  color: var(--aicss-accent);
  font-size: 13px;
  cursor: pointer;
  padding: 0;
}
.evo-thresholds {
  margin: 12px 0 0;
  font-size: 12px;
  color: var(--aicss-muted);
}

.evo-loading {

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
.panel__count {
  font-size: 11px;
  color: var(--aicss-subtle);
  font-variant-numeric: tabular-nums;
}

/* 工具行：筛选胶囊 + 搜索 */
.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 14px;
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
.search {
  width: 280px;
}

/* 进化档案 */
.evo-list {
  list-style: none;
  margin: 12px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.evo-card {
  padding: 14px 16px;
  border-radius: 14px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  transition: border-color 0.15s ease;
}
.evo-card:hover {
  border-color: color-mix(in srgb, var(--aicss-accent) 38%, var(--aicss-border));
}
.evo-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.evo-title-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.evo-title {
  margin: 0;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  font-weight: 700;
  color: var(--aicss-text);
}
.evo-open {
  flex: 0 0 auto;
  height: 26px;
  padding: 0 10px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: transparent;
  color: var(--aicss-accent-text);
  font: inherit;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s ease;
}
.evo-open:hover {
  background: var(--aicss-accent-soft);
}
.evo-signature {
  margin: 6px 0 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--aicss-subtle);
}

.evo-metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-top: 10px;
}
.evo-metric {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.evo-metric > span {
  font-size: 11px;
  color: var(--aicss-muted);
}
.evo-metric > strong {
  font-size: 15px;
  font-weight: 700;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.evo-bar {
  height: 5px;
  margin-top: 3px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  overflow: hidden;
}
.evo-bar i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: linear-gradient(
    90deg,
    var(--aicss-accent),
    color-mix(in srgb, var(--aicss-accent) 55%, var(--aicss-surface))
  );
}

.evo-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 10px;
  font-size: 11px;
  color: var(--aicss-muted);
}

.evo-error {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  margin-top: 10px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
  font-size: 11px;
  line-height: 1.5;
}
.evo-error strong {
  flex: 0 0 auto;
  font-weight: 700;
}
.evo-error span {
  min-width: 0;
  word-break: break-word;
}
.evo-missing {
  margin: 10px 0 0;
  font-size: 11px;
  color: var(--aicss-subtle);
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
.evo-pager {
  display: flex;
  justify-content: flex-end;
  padding-top: 12px;
}

.evo-footnote {
  margin: 0;
  font-size: 11px;
  line-height: 1.6;
  color: var(--aicss-subtle);
}

@media (max-width: 900px) {
  .evo-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .search {
    width: 100%;
  }
}
</style>
