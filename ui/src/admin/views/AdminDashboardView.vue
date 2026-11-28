<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useAdminStore } from '@/shared/stores/admin'
import type { AdminDashboardSummary } from '@/admin/services/admin-dashboard'
import { getAdminDashboardSummary } from '@/admin/services/admin-dashboard'
import {
  getAgentEvolutionOverview,
  type AgentEvolutionOverview,
} from '@/shared/services/admin-agent-evolution'
import { getErrorMessage } from '@/shared/utils/error'
import { formatTimestampShort } from '@/shared/utils/time-formatter'
import { formatMilliseconds } from '@/shared/utils/duration'
import { semanticLabel } from '@/admin/utils/semantic-labels'
import { buildTrendPolyline, toFiniteNumber } from '@/admin/utils/trend-polyline'

const { t } = useI18n()
const adminStore = useAdminStore()

const loading = ref(false)
const evolution = ref<AgentEvolutionOverview | null>(null)
const loadedAt = ref(0)
const summary = ref<AdminDashboardSummary>({
  workflows: { total: 0, published: 0, draft: 0 },
  apps: { total: 0, published: 0 },
  users: { total: 0, active: 0 },
  models: { total: 0, active: 0 },
  agentPool: { total: 0, enabled: 0 },
  mcp: { total: 0, published: 0 },
  tools: { total: 0 },
  skills: { total: 0, enabled: 0 },
  plans: { total: 0, active: 0 },
  redeemCodes: { total: 0, unused: 0 },
  storage: { active_backend: '', files: 0, size: 0 },
  routing: {
    total_count: 0,
    success_count: 0,
    fallback_count: 0,
    total_credits: 0,
    avg_latency_ms: 0,
    agent_pool_hit_rate: 0,
    tool_pool_hit_rate: 0,
  },
  routingStats: {
    total_count: 0,
    success_count: 0,
    fallback_count: 0,
    success_rate: 0,
    fallback_rate: 0,
    total_credits: 0,
    avg_latency_ms: 0,
    agent_pool_hit_rate: 0,
    tool_pool_hit_rate: 0,
    by_status: {},
  },
  routingTrend: [],
  recentRoutingLogs: [],
  audits: [],
  recycleBin: 0,
  costs: { total_credits: 0, total_requests: 0, avg_cost_per_request: 0 },
})

const adminPermissions = computed(() => adminStore.admin.permissions)

/**
 * 首屏数据是否仍在加载。`loadedAt === 0` 表示尚未成功拿到任何快照，
 * 此时所有指标统一显示占位符「—」，禁止用 0 / 0.0% / 0B 冒充真实数据
 * （2026-11-13 实测：首屏 0~5s 满屏零值，用户误以为系统无数据）。
 */
const pending = computed(() => loading.value || loadedAt.value === 0)

const formatNumber = (value: number) => Number(value || 0).toLocaleString()

// 平均延迟：毫秒 → 统一「秒」口径（utils/duration.ts 单一权威实现）
const formatLatency = (value: number | undefined | null) =>
  value == null ? '--' : formatMilliseconds(Number(value), t)

const formatSize = (size: number) => {
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = size
  let index = 0
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024
    index += 1
  }
  const rounded = index === 0 ? Math.round(value) : Math.round(value * 10) / 10
  return `${rounded} ${units[index]}`
}

const TREND_W = 640
const TREND_H = 160
const TREND_PAD_X = 8
const TREND_PAD_Y = 16

// 折线坐标构造与数值归一收敛在 utils/trend-polyline（可单测的纯函数）：
// 序列里任何非数字都会让 SVG points 出现 NaN，浏览器直接拒绝渲染该属性。
const trendPolylineOf = (values: Array<number | null | undefined>) =>
  buildTrendPolyline(values, {
    width: TREND_W,
    height: TREND_H,
    padX: TREND_PAD_X,
    padY: TREND_PAD_Y,
  })

const trendRequestsLine = computed(() => {
  return trendPolylineOf(summary.value.routingTrend.map((point) => point?.request_count))
})

const trendFallbackLine = computed(() => {
  return trendPolylineOf(summary.value.routingTrend.map((point) => point?.fallback_count))
})

const trendLabels = computed(() => {
  const format = (timestamp: number) => {
    const date = new Date(toFiniteNumber(timestamp) * 1000)
    return `${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
  }
  const points = summary.value.routingTrend
  if (!points.length) return []
  const stepX = (TREND_W - TREND_PAD_X * 2) / Math.max(points.length - 1, 1)
  return points.map((point, index) => ({
    x: TREND_PAD_X + index * stepX,
    label: format(point?.timestamp),
  }))
})

const routingTrendPeak = computed(() => {
  const points = summary.value.routingTrend
  if (!points.length) return 0
  return Math.max(...points.map((point) => toFiniteNumber(point?.request_count)))
})

const routingTrendTotal = computed(() => {
  return summary.value.routingTrend.reduce(
    (total, point) => total + toFiniteNumber(point?.request_count),
    0,
  )
})

const auditActionLabel = (action: string) => {
  const labels: Record<string, string> = {
    create: t('admin.auditLogs.actionCreate'),
    update: t('admin.auditLogs.actionUpdate'),
    disable: t('admin.auditLogs.actionDisable'),
    enable: t('admin.auditLogs.actionEnable'),
    delete: t('admin.auditLogs.actionDelete'),
    reset_password: t('admin.auditLogs.actionResetPassword'),
    revoke_sessions: t('admin.auditLogs.actionRevokeSessions'),
  }
  return labels[action] || action
}

const routingStatusColor = (status: string) => {
  if (status === 'success') return 'green'
  if (status === 'fallback') return 'orange'
  return 'red'
}

const domainCards = computed(() => {
  const permissions = adminPermissions.value
  const cards = [
    {
      key: 'workflows',
      permission: 'workflow:read',
      title: t('admin.dashboard.workflows'),
      value: summary.value.workflows.total,
      details: [
        { label: t('admin.dashboard.published'), value: summary.value.workflows.published },
        { label: t('admin.dashboard.draft'), value: summary.value.workflows.draft },
      ],
    },
    {
      key: 'apps',
      permission: 'app:read',
      title: t('admin.dashboard.apps'),
      value: summary.value.apps.total,
      details: [{ label: t('admin.dashboard.published'), value: summary.value.apps.published }],
    },
    {
      key: 'users',
      permission: 'user:read',
      title: t('admin.dashboard.users'),
      value: summary.value.users.total,
      details: [{ label: t('admin.dashboard.active'), value: summary.value.users.active }],
    },
    {
      key: 'models',
      permission: 'model_pool:read',
      title: t('admin.dashboard.models'),
      value: summary.value.models.total,
      details: [{ label: t('admin.dashboard.active'), value: summary.value.models.active }],
    },
    {
      key: 'agentPool',
      permission: 'agent_pool:read',
      title: t('admin.dashboard.agentPool'),
      value: summary.value.agentPool.total,
      details: [
        { label: t('admin.dashboard.enabled'), value: summary.value.agentPool.enabled },
      ],
    },
    {
      key: 'mcp',
      permission: 'mcp:read',
      title: t('admin.dashboard.mcp'),
      value: summary.value.mcp.total,
      details: [{ label: t('admin.dashboard.published'), value: summary.value.mcp.published }],
    },
    {
      key: 'tools',
      permission: 'tool:read',
      title: t('admin.dashboard.tools'),
      value: summary.value.tools.total,
      details: [],
    },
    {
      key: 'skills',
      permission: 'skill:read',
      title: t('admin.dashboard.skills'),
      value: summary.value.skills.total,
      details: [{ label: t('admin.dashboard.enabled'), value: summary.value.skills.enabled }],
    },
    {
      key: 'plans',
      permission: 'plan:read',
      title: t('admin.dashboard.plans'),
      value: summary.value.plans.total,
      details: [{ label: t('admin.dashboard.enabled'), value: summary.value.plans.active }],
    },
    {
      key: 'redeemCodes',
      permission: 'redeem_code:read',
      title: t('admin.dashboard.redeemCodes'),
      value: summary.value.redeemCodes.total,
      details: [
        { label: t('admin.dashboard.unused'), value: summary.value.redeemCodes.unused },
      ],
    },
  ]
  return cards.filter((card) => permissions.includes(card.permission))
})

/**
 * 各区块按权限显隐。
 *
 * 历史缺陷：路由/存储/运营/最近记录等区块**无条件渲染**，无权限的管理员（如
 * finance）看到的是「0 请求、0 文件、空列表」的整屏零值，误以为系统数据不共通
 * 或后台坏了（2026-11-03 实测）。公共数据本来就全局共用，无权限的板块应直接
 * 隐藏，只展示该角色能读的域。
 */
const canReadRouting = computed(() => adminPermissions.value.includes('routing_log:read'))
const canReadStorage = computed(() => adminPermissions.value.includes('storage:read'))
const canReadRecycle = computed(() => adminPermissions.value.includes('recycle_bin:read'))
const canReadCost = computed(() => adminPermissions.value.includes('cost_stats:read'))
const canReadAudit = computed(() => adminPermissions.value.includes('audit_log:read'))
const showOpsCard = computed(() => canReadRecycle.value || canReadCost.value)
const showRecentSection = computed(() => canReadAudit.value || canReadRouting.value)

const quickEntries = computed(() => {
  const permissions = adminPermissions.value
  return [
    {
      key: 'workflows',
      to: '/admin/workflows',
      permission: 'workflow:read',
      title: t('admin.dashboard.quickWorkflow'),
      description: t('admin.dashboard.quickWorkflowDescription'),
    },
    {
      key: 'apps',
      to: '/admin/apps',
      permission: 'app:read',
      title: t('admin.dashboard.quickApps'),
      description: t('admin.dashboard.quickAppsDescription'),
    },
    {
      key: 'users',
      to: '/admin/users',
      permission: 'user:read',
      title: t('admin.dashboard.quickUsers'),
      description: t('admin.dashboard.quickUsersDescription'),
    },
    {
      key: 'agentPool',
      to: '/admin/pool-governance',
      permission: 'agent_pool:read',
      title: t('admin.dashboard.quickAgentPool'),
      description: t('admin.dashboard.quickAgentPoolDescription'),
    },
    {
      key: 'models',
      to: '/admin/models',
      permission: 'model_pool:read',
      title: t('admin.dashboard.quickModels'),
      description: t('admin.dashboard.quickModelsDescription'),
    },
    {
      key: 'logs',
      to: '/admin/routing-logs',
      permission: 'routing_log:read',
      title: t('admin.dashboard.quickLogs'),
      description: t('admin.dashboard.quickLogsDescription'),
    },
    {
      key: 'audit',
      to: '/admin/audit-logs',
      permission: 'audit_log:read',
      title: t('admin.dashboard.quickAudit'),
      description: t('admin.dashboard.quickAuditDescription'),
    },
    {
      key: 'storage',
      to: '/admin/storage',
      permission: 'storage:read',
      title: t('admin.dashboard.quickStorage'),
      description: t('admin.dashboard.quickStorageDescription'),
    },
    {
      key: 'cost',
      to: '/admin/cost-stats',
      permission: 'cost_stats:read',
      title: t('admin.dashboard.quickCost'),
      description: t('admin.dashboard.quickCostDescription'),
    },
    {
      key: 'recycle',
      to: '/admin/recycle-bin',
      permission: 'recycle_bin:read',
      title: t('admin.dashboard.quickRecycle'),
      description: t('admin.dashboard.quickRecycleDescription'),
    },
  ].filter((entry) => permissions.includes(entry.permission))
})

const evolutionTotals = computed(() => {
  const items = evolution.value?.items || []
  return {
    managed: evolution.value?.totals.managed ?? 0,
    published: evolution.value?.totals.published ?? 0,
    calls: items.reduce((total, item) => total + item.episodes, 0),
    failed: items.reduce((total, item) => total + item.failed, 0),
  }
})

const loadEvolution = async () => {
  try {
    const resp = await getAgentEvolutionOverview(50)
    evolution.value = resp.data
  } catch {
    evolution.value = null
  }
}

const loadSummary = async () => {
  loading.value = true
  try {
    summary.value = await getAdminDashboardSummary(adminPermissions.value)
    loadedAt.value = Date.now()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.dashboard.loadFailed')))
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadSummary()
  void loadEvolution()
})
</script>

<template>
  <section class="space-y-8">
    <header class="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
      <div>
        <p class="text-sm font-medium uppercase tracking-[0.2em] text-sky-600">
          {{ t('admin.dashboard.eyebrow') }}
        </p>
        <h1 class="mt-3 text-3xl font-semibold tracking-tight text-slate-900">
          {{ t('admin.dashboard.title') }}
        </h1>
        <p class="mt-3 max-w-3xl text-sm leading-6 text-slate-500">
          {{ t('admin.dashboard.description') }}
        </p>
      </div>
      <a-button type="outline" :loading="loading" @click="loadSummary">
        {{ t('admin.dashboard.refresh') }}
      </a-button>
    </header>

    <section v-if="domainCards.length">
      <div class="flex items-end justify-between gap-4">
        <div>
          <h2 class="text-xl font-semibold text-slate-900">
            {{ t('admin.dashboard.resourceTitle') }}
          </h2>
          <p class="mt-1 text-sm text-slate-500">{{ t('admin.dashboard.resourceDescription') }}</p>
        </div>
        <p v-if="loadedAt" class="shrink-0 text-xs text-slate-400">
          {{ t('admin.dashboard.updatedAt', { time: new Date(loadedAt).toLocaleTimeString() }) }}
        </p>
      </div>

      <div class="mt-4 grid gap-4 md:grid-cols-2 xl:grid-cols-4">
        <article
          v-for="card in domainCards"
          :key="card.key"
          class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
        >
          <p class="text-sm font-medium text-slate-500">{{ card.title }}</p>
          <div class="mt-3 min-h-[2.75rem]">
            <div
              v-if="loading"
              class="h-11 w-20 animate-pulse rounded-lg bg-slate-100"
              aria-hidden="true"
            />
            <strong v-else class="block text-3xl font-semibold tracking-tight text-slate-900">
              {{ formatNumber(card.value) }}
            </strong>
          </div>
          <div v-if="card.details.length" class="mt-3 flex flex-wrap gap-x-4 gap-y-1">
            <span v-for="detail in card.details" :key="detail.label" class="text-sm text-slate-500">
              {{ detail.label }}
              <strong class="font-semibold text-slate-700">{{
                pending ? '—' : formatNumber(detail.value)
              }}</strong>
            </span>
          </div>
        </article>
      </div>
    </section>

    <section
      v-if="evolution && evolutionTotals.managed > 0"
      class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
    >
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 class="text-lg font-semibold text-slate-900">
            {{ t('admin.agentEvolution.dashboardTitle') }}
          </h2>
          <p class="mt-1 text-sm text-slate-500">
            {{ t('admin.agentEvolution.dashboardDescription') }}
          </p>
        </div>
        <router-link
          to="/admin/observability/agent-evolution"
          class="text-sm font-medium text-blue-600 hover:underline"
        >
          {{ t('admin.agentEvolution.viewDetails') }}
        </router-link>
      </div>
      <div class="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <div v-for="entry in [
          { key: 'managed', value: evolutionTotals.managed },
          { key: 'published', value: evolutionTotals.published },
          { key: 'calls', value: evolutionTotals.calls },
          { key: 'failed', value: evolutionTotals.failed },
        ]" :key="entry.key" class="rounded-md bg-slate-50 p-3">
          <p class="text-xs text-slate-500">{{ t(`admin.agentEvolution.stats.${entry.key}`) }}</p>
          <strong class="mt-1 block text-2xl font-semibold text-slate-900">
            {{ formatNumber(entry.value) }}
          </strong>
        </div>
      </div>
    </section>

    <section
      v-if="canReadRouting || canReadStorage || showOpsCard"
      class="grid gap-4 xl:grid-cols-3"
    >
      <article
        v-if="canReadRouting"
        class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
      >
        <div class="flex items-start justify-between gap-4">
          <div>
            <h2 class="text-lg font-semibold text-slate-900">
              {{ t('admin.dashboard.routingTitle') }}
            </h2>
            <p class="mt-1 text-sm text-slate-500">{{ t('admin.dashboard.routingDescription') }}</p>
          </div>
          <router-link
            v-if="adminPermissions.includes('routing_log:read')"
            to="/admin/routing-logs"
            class="shrink-0 text-sm font-medium text-sky-600 hover:underline"
          >
            {{ t('admin.dashboard.quickAction') }}
          </router-link>
        </div>
        <div class="mt-4 grid grid-cols-2 gap-x-3 gap-y-4 sm:grid-cols-3">
          <div>
            <p class="text-xs text-slate-500">{{ t('admin.dashboard.totalRequests') }}</p>
            <strong class="mt-1 block text-xl text-slate-900">{{
              pending ? '—' : formatNumber(summary.routingStats.total_count)
            }}</strong>
          </div>
          <div>
            <p class="text-xs text-slate-500">{{ t('admin.dashboard.successRate') }}</p>
            <strong class="mt-1 block text-xl text-green-600">{{
              pending ? '—' : `${(summary.routingStats.success_rate * 100).toFixed(1)}%`
            }}</strong>
          </div>
          <div>
            <p class="text-xs text-slate-500">{{ t('admin.dashboard.fallbackRate') }}</p>
            <strong class="mt-1 block text-xl text-amber-600">{{
              pending ? '—' : `${(summary.routingStats.fallback_rate * 100).toFixed(1)}%`
            }}</strong>
          </div>
          <div>
            <p class="text-xs text-slate-500">{{ t('admin.dashboard.avgLatency') }}</p>
            <strong class="mt-1 block text-xl text-slate-900">{{
              pending ? '—' : formatLatency(summary.routingStats.avg_latency_ms)
            }}</strong>
          </div>
          <div>
            <p class="text-xs text-slate-500">{{ t('admin.dashboard.totalCredits') }}</p>
            <strong class="mt-1 block text-xl text-slate-900">{{
              pending ? '—' : formatNumber(summary.routingStats.total_credits)
            }}</strong>
          </div>
          <div>
            <p class="text-xs text-slate-500">{{ t('admin.dashboard.agentPoolHitRate') }}</p>
            <strong class="mt-1 block text-xl text-slate-900">{{
              pending ? '—' : `${(summary.routingStats.agent_pool_hit_rate * 100).toFixed(1)}%`
            }}</strong>
          </div>
        </div>
      </article>

      <article
        v-if="canReadStorage"
        class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
      >
        <div class="flex items-start justify-between gap-4">
          <div>
            <h2 class="text-lg font-semibold text-slate-900">
              {{ t('admin.dashboard.storageTitle') }}
            </h2>
            <p class="mt-1 text-sm text-slate-500">{{ t('admin.dashboard.storageDescription') }}</p>
          </div>
          <router-link
            v-if="adminPermissions.includes('storage:read')"
            to="/admin/storage"
            class="shrink-0 text-sm font-medium text-sky-600 hover:underline"
          >
            {{ t('admin.dashboard.quickAction') }}
          </router-link>
        </div>
        <dl class="mt-4 space-y-3 text-sm">
          <div class="flex items-center justify-between border-b border-slate-100 pb-2">
            <dt class="text-slate-500">{{ t('admin.dashboard.activeBackend') }}</dt>
            <dd class="font-medium text-slate-800">
              {{ pending ? '—' : summary.storage.active_backend || '-' }}
            </dd>
          </div>
          <div class="flex items-center justify-between border-b border-slate-100 pb-2">
            <dt class="text-slate-500">{{ t('admin.dashboard.storedFiles') }}</dt>
            <dd class="font-medium text-slate-800">
              {{ pending ? '—' : formatNumber(summary.storage.files) }}
            </dd>
          </div>
          <div class="flex items-center justify-between">
            <dt class="text-slate-500">{{ t('admin.dashboard.storedSize') }}</dt>
            <dd class="font-medium text-slate-800">
              {{ pending ? '—' : formatSize(summary.storage.size) }}
            </dd>
          </div>
        </dl>
      </article>

      <article
        v-if="showOpsCard"
        class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
      >
        <div class="flex items-start justify-between gap-4">
          <div>
            <h2 class="text-lg font-semibold text-slate-900">
              {{ t('admin.dashboard.operationsTitle') }}
            </h2>
            <p class="mt-1 text-sm text-slate-500">
              {{ t('admin.dashboard.operationsDescription') }}
            </p>
          </div>
          <router-link
            v-if="adminPermissions.includes('recycle_bin:read')"
            to="/admin/recycle-bin"
            class="shrink-0 text-sm font-medium text-sky-600 hover:underline"
          >
            {{ t('admin.dashboard.quickAction') }}
          </router-link>
        </div>
        <div class="mt-4 grid grid-cols-2 gap-3">
          <div v-if="canReadRecycle">
            <p class="text-xs text-slate-500">{{ t('admin.dashboard.pendingRecycle') }}</p>
            <strong class="mt-1 block text-xl text-rose-600">{{
              pending ? '—' : formatNumber(summary.recycleBin)
            }}</strong>
          </div>
          <div v-if="canReadCost">
            <p class="text-xs text-slate-500">{{ t('admin.dashboard.costCredits') }}</p>
            <strong class="mt-1 block text-xl text-slate-900">{{
              pending ? '—' : formatNumber(summary.costs.total_credits)
            }}</strong>
          </div>
          <div v-if="canReadCost">
            <p class="text-xs text-slate-500">{{ t('admin.dashboard.costRequests') }}</p>
            <strong class="mt-1 block text-xl text-slate-900">{{
              pending ? '—' : formatNumber(summary.costs.total_requests)
            }}</strong>
          </div>
          <div v-if="canReadCost">
            <p class="text-xs text-slate-500">{{ t('admin.dashboard.costAvg') }}</p>
            <strong class="mt-1 block text-xl text-slate-900">{{
              pending ? '—' : summary.costs.avg_cost_per_request
            }}</strong>
          </div>
        </div>
      </article>
    </section>

    <section
      v-if="canReadRouting && summary.routingTrend.length"
      class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
    >
      <div class="flex items-start justify-between gap-4">
        <div>
          <h2 class="text-lg font-semibold text-slate-900">
            {{ t('admin.dashboard.routingTrendTitle') }}
          </h2>
          <p class="mt-1 text-sm text-slate-500">{{ t('admin.dashboard.routingTrendDescription') }}</p>
        </div>
        <div class="flex items-center gap-5 text-xs text-slate-500">
          <span class="flex items-center gap-1.5">
            <span class="inline-block h-2 w-2 rounded-full bg-sky-500" />
            {{ t('admin.dashboard.trendRequests') }}
          </span>
          <span class="flex items-center gap-1.5">
            <span class="inline-block h-2 w-2 rounded-full bg-amber-500" />
            {{ t('admin.dashboard.trendFallback') }}
          </span>
        </div>
      </div>
      <div class="mt-3 grid gap-6 lg:grid-cols-[1fr_auto] lg:items-center">
        <div class="min-w-0">
          <svg
            viewBox="0 0 640 160"
            class="h-40 w-full text-slate-200"
            preserveAspectRatio="none"
            aria-hidden="true"
          >
            <line x1="8" y1="16" x2="632" y2="16" stroke="currentColor" stroke-width="1" />
            <line x1="8" y1="80" x2="632" y2="80" stroke="currentColor" stroke-width="1" />
            <line x1="8" y1="144" x2="632" y2="144" stroke="currentColor" stroke-width="1" />
            <polyline
              :points="trendRequestsLine"
              fill="none"
              stroke="#0ea5e9"
              stroke-width="2.5"
              stroke-linejoin="round"
              stroke-linecap="round"
            />
            <polyline
              :points="trendFallbackLine"
              fill="none"
              stroke="#f59e0b"
              stroke-width="2.5"
              stroke-linejoin="round"
              stroke-linecap="round"
            />
          </svg>
          <div class="relative h-4 text-[10px] text-slate-400">
            <span
              v-for="label in trendLabels"
              :key="label.x"
              class="absolute -translate-x-1/2"
              :style="{ left: `${(label.x / TREND_W) * 100}%` }"
            >
              {{ label.label }}
            </span>
          </div>
        </div>
        <dl class="grid grid-cols-2 gap-3 lg:grid-cols-1">
          <div class="rounded-lg bg-slate-50 px-4 py-3">
            <dt class="text-xs text-slate-500">{{ t('admin.dashboard.totalRequests') }}</dt>
            <dd class="mt-1 text-lg font-semibold text-slate-900">
              {{ formatNumber(routingTrendTotal) }}
            </dd>
          </div>
          <div class="rounded-lg bg-slate-50 px-4 py-3">
            <dt class="text-xs text-slate-500">{{ t('admin.dashboard.trendPeak') }}</dt>
            <dd class="mt-1 text-lg font-semibold text-slate-900">
              {{ formatNumber(routingTrendPeak) }}
            </dd>
          </div>
        </dl>
      </div>
    </section>

    <section v-if="showRecentSection" class="grid gap-4 xl:grid-cols-2">
      <article
        v-if="canReadAudit"
        class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
      >
        <div class="flex items-start justify-between gap-4">
          <div>
            <h2 class="text-lg font-semibold text-slate-900">
              {{ t('admin.dashboard.recentAuditTitle') }}
            </h2>
            <p class="mt-1 text-sm text-slate-500">{{ t('admin.dashboard.recentDescription') }}</p>
          </div>
          <router-link
            v-if="adminPermissions.includes('audit_log:read')"
            to="/admin/audit-logs"
            class="shrink-0 text-sm font-medium text-sky-600 hover:underline"
          >
            {{ t('admin.dashboard.quickAction') }}
          </router-link>
        </div>
        <ul v-if="summary.audits.length" class="mt-4">
          <li
            v-for="log in summary.audits"
            :key="log.id"
            class="flex items-start justify-between gap-3 border-b border-slate-100 py-3 last:border-0"
          >
            <div class="min-w-0">
              <p class="truncate text-sm font-medium text-slate-800">
                {{ log.action_label || auditActionLabel(log.action) }} ·
                <template v-if="log.resource_name">
                  <span class="text-slate-900">{{ log.resource_name }}</span>
                </template>
                <template v-else>
                  {{ log.resource_label || semanticLabel('resource_type', String(log.resource_type ?? ''), '-') }}
                </template>
              </p>
              <p class="mt-1 truncate text-xs text-slate-400">
                {{ log.admin_user_name || log.account_name || '-' }} ·
                {{ formatTimestampShort(log.created_at) }}
              </p>
            </div>
            <a-tag size="small" color="arcoblue">{{ log.resource_label || semanticLabel('resource_type', String(log.resource_type ?? ''), '-') }}</a-tag>
          </li>
        </ul>
        <p v-else class="py-8 text-center text-sm text-slate-400">
          {{ t('admin.dashboard.empty') }}
        </p>
      </article>

      <article
        v-if="canReadRouting"
        class="rounded-lg border border-slate-200 bg-white p-5 shadow-sm"
      >
        <div class="flex items-start justify-between gap-4">
          <div>
            <h2 class="text-lg font-semibold text-slate-900">
              {{ t('admin.dashboard.recentRoutingTitle') }}
            </h2>
            <p class="mt-1 text-sm text-slate-500">{{ t('admin.dashboard.recentDescription') }}</p>
          </div>
          <router-link
            v-if="adminPermissions.includes('routing_log:read')"
            to="/admin/routing-logs"
            class="shrink-0 text-sm font-medium text-sky-600 hover:underline"
          >
            {{ t('admin.dashboard.quickAction') }}
          </router-link>
        </div>
        <ul v-if="summary.recentRoutingLogs.length" class="mt-4">
          <li
            v-for="log in summary.recentRoutingLogs"
            :key="log.id"
            class="flex items-start justify-between gap-3 border-b border-slate-100 py-3 last:border-0"
          >
            <div class="min-w-0">
              <p class="truncate text-sm font-medium text-slate-800">
                {{ log.user_query || log.id }}
              </p>
              <p class="mt-1 truncate text-xs text-slate-400">
                {{ semanticLabel('execution_mode', String(log.routing_decision?.execution_mode ?? ''), '-') }} ·
                {{ formatTimestampShort(log.created_at) }}
              </p>
            </div>
            <a-tag size="small" :color="routingStatusColor(log.status)">
              {{ semanticLabel('routing_status', String(log.status ?? ''), log.status || '-') }}
            </a-tag>
          </li>
        </ul>
        <p v-else class="py-8 text-center text-sm text-slate-400">
          {{ t('admin.dashboard.empty') }}
        </p>
      </article>
    </section>

    <section>
      <div>
        <h2 class="text-xl font-semibold text-slate-900">{{ t('admin.dashboard.quickTitle') }}</h2>
        <p class="mt-1 text-sm text-slate-500">{{ t('admin.dashboard.quickDescription') }}</p>
      </div>

      <div class="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <RouterLink
          v-for="entry in quickEntries"
          :key="entry.key"
          :to="entry.to"
          class="group flex items-center justify-between gap-3 rounded-lg border border-slate-200 bg-white p-4 shadow-sm transition hover:-translate-y-0.5 hover:border-sky-200 hover:bg-sky-50"
        >
          <div class="min-w-0">
            <h3 class="truncate text-sm font-semibold text-slate-900">{{ entry.title }}</h3>
            <p class="mt-1 truncate text-xs leading-5 text-slate-500">{{ entry.description }}</p>
          </div>
          <svg
            class="shrink-0 text-sky-600 transition group-hover:translate-x-0.5"
            viewBox="0 0 24 24"
            width="16"
            height="16"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path d="M5 12h14M13 6l6 6-6 6" />
          </svg>
        </RouterLink>
      </div>
    </section>
  </section>
</template>

<style scoped>
/* AICSS 化仪表盘卡片：更克制的边框与阴影，主色收敛到品牌蓝 */
.admin-layout :deep(article) {
  border-color: var(--aicss-border) !important;
  background: var(--aicss-surface) !important;
  box-shadow: var(--aicss-shadow-card) !important;
}

.admin-layout :deep(article:hover) {
  border-color: var(--aicss-border-strong) !important;
}

.admin-layout :deep(h1),
.admin-layout :deep(h2),
.admin-layout :deep(h3) {
  color: var(--aicss-text) !important;
}

.admin-layout :deep(p) {
  color: var(--aicss-muted) !important;
}

.admin-layout :deep(.text-slate-900),
.admin-layout :deep(.text-slate-800),
.admin-layout :deep(.text-slate-700),
.admin-layout :deep(.text-slate-500),
.admin-layout :deep(.text-slate-400) {
  color: var(--aicss-text-2) !important;
}

.admin-layout :deep(.text-sky-600),
.admin-layout :deep(.text-green-600),
.admin-layout :deep(.text-amber-600),
.admin-layout :deep(.text-rose-600) {
  color: var(--aicss-accent-text) !important;
}
</style>
