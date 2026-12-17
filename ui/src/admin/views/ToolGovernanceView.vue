<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import {
  batchUpdateRisk,
  createToolPolicy,
  deleteToolPolicy,
  getApprovalInsights,
  getToolGovernanceStats,
  getToolRuntimeDiagnostics,
  listToolPolicies,
  setToolPolicyStatus,
  updateToolPolicy,
} from '@/admin/services/admin-tool-governance'
import { getErrorMessage } from '@/shared/utils/error'
import { semanticLabel } from '@/admin/utils/semantic-labels'
import GovernanceModeBanner from '@/admin/components/GovernanceModeBanner.vue'
import { useAdminStore } from '@/shared/stores/admin'
import { listSubPoolDefinitions, type SubPoolDefinition } from '@/admin/services/sub-pool-definition'
import AppPagination from '@/shared/components/AppPagination.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'

const props = withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false })

type ToolPolicy = {
  id: string
  tool_id: string
  tool_name: string
  source_type: string
  provider_id: string
  risk_level: string
  allowed_pools: string[]
  enabled: boolean
  require_confirmation: boolean
  execution_mode?: string
  timeout_kind?: string
  timeout_ms?: number | null
  cancellation_supported?: boolean | null
  max_concurrency?: number | null
  description: string
  created_at?: number
  updated_at?: number
}

type GovernanceStats = {
  total: number
  enabled: number
  disabled: number
  enabled_rate: number
  risk_distribution: Record<string, number>
  source_distribution: Record<string, number>
}

type RuntimeToolStat = {
  tool: string
  calls: number
  success: number
  error: number
  timeout: number
  cancelled: number
  concurrency_rejected: number
  avg_ms: number
  max_ms: number
  last_problem: string
}

type RuntimeDiagnostics = {
  tools: RuntimeToolStat[]
  recent: Array<{ at: number; tool: string; outcome: string; duration_ms: number; message: string }>
  active_workers: Array<{ tool: string; message_key: string; started_at: number }>
  schedule?: {
    batches: number
    parallel_batches: number
    parallel_rounds: number
    conflict_batches: number
    fallback_serial: number
  }
}

type ApprovalInsightProposal = {
  tool_name: string
  approved_count: number
  summary: string
  suggested_policy: string
}

type ApprovalInsightBreaker = {
  tool_name: string
  denial_count: number
  signature: string
  action: string
}

type ApprovalInsights = {
  proposals: ApprovalInsightProposal[]
  circuit_breakers: ApprovalInsightBreaker[]
  stats: Record<string, number>
}

const RISK_LEVELS = ['safe', 'low', 'medium', 'high', 'sensitive', 'dangerous']
const SOURCE_TYPES = ['api_tool', 'mcp', 'skill', 'builtin', 'knowledge', 'workflow', 'agent_binding']

const { t } = useI18n()
const adminStore = useAdminStore()

// 写操作需 tool_governance:manage；仅具 tool_governance:read 的角色（如 viewer）只读浏览
const canManage = computed(() => adminStore.hasPermission('tool_governance:manage'))

const loading = ref(false)
const actionLoading = ref(false)

const policies = ref<ToolPolicy[]>([])
const agentPools = ref<SubPoolDefinition[]>([])
const insights = ref<ApprovalInsights | null>(null)
const diagnostics = ref<RuntimeDiagnostics | null>(null)
const diagnosticsLoading = ref(false)
const insightsLoading = ref(false)
const insightsDays = ref(90)
const stats = ref<GovernanceStats>({
  total: 0,
  enabled: 0,
  disabled: 0,
  enabled_rate: 0,
  risk_distribution: {},
  source_distribution: {},
})

const filters = ref({
  current_page: 1,
  page_size: 20,
  source_type: '',
  risk_level: '',
  enabled: '',
  keyword: '',
})

const policyPaginator = ref({ total_record: 0, total_page: 0, current_page: 1, page_size: 20 })

const selectedIds = ref<string[]>([])
const batchRiskLevel = ref('medium')
const batchModalVisible = ref(false)

const modalVisible = ref(false)
const editMode = ref(false)
const editingId = ref('')
const form = ref({
  tool_id: '',
  tool_name: '',
  source_type: 'api_tool',
  risk_level: 'medium',
  allowed_pools: [] as string[],
  require_confirmation: true,
  execution_mode: '' as '' | 'inline' | 'worker',
  timeout_kind: '' as '' | 'timed' | 'none',
  timeout_seconds: undefined as number | undefined,
  cancellation_supported: '' as '' | 'yes' | 'no',
  max_concurrency: undefined as number | undefined,
  description: '',
})

const agentPoolOptions = computed(() =>
  agentPools.value.map((pool) => ({ value: pool.name, label: pool.label || pool.name })),
)

const riskColor = (risk: string) =>
  ({
    safe: 'green',
    low: 'green',
    medium: 'blue',
    high: 'orange',
    sensitive: 'orangered',
    dangerous: 'red',
  } as Record<string, string>)[risk] || 'gray'

const enabledRatePercent = computed(() => `${Math.round((stats.value.enabled_rate || 0) * 100)}%`)

const contractTags = (policy: ToolPolicy) => {
  const tags: string[] = []
  if (policy.execution_mode) {
    tags.push(t(`admin.toolGovernance.options.${policy.execution_mode}`))
  }
  if (policy.timeout_kind === 'none') {
    tags.push(t('admin.toolGovernance.options.none'))
  } else if (policy.timeout_ms) {
    tags.push(`${t('admin.toolGovernance.options.timed')} ${policy.timeout_ms / 1000}s`)
  }
  if (policy.max_concurrency) {
    tags.push(t('admin.toolGovernance.contract.concurrency', { n: policy.max_concurrency }))
  }
  if (policy.cancellation_supported === false) {
    tags.push(t('admin.toolGovernance.contract.noStop'))
  }
  return tags
}

const riskEntries = computed(() => Object.entries(stats.value.risk_distribution || {}))
const sourceEntries = computed(() => Object.entries(stats.value.source_distribution || {}))

const loadPolicies = async () => {
  loading.value = true
  try {
    const result = await listToolPolicies({
      current_page: filters.value.current_page,
      page_size: filters.value.page_size,
      source_type: filters.value.source_type,
      risk_level: filters.value.risk_level,
      enabled: filters.value.enabled,
      keyword: filters.value.keyword,
    })
    const data = (result as { data?: { list?: ToolPolicy[]; paginator?: typeof policyPaginator.value } }).data
    policies.value = data?.list || []
    policyPaginator.value = data?.paginator || policyPaginator.value
    selectedIds.value = []
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolGovernance.messages.loadPoliciesFailed')))
  } finally {
    loading.value = false
  }
}
const { page: policyPage, pageSize: policyPageSize } = paginationFromState(filters)
const policyTotal = computed(() => policyPaginator.value.total_record)
const { onPageChange: onPolicyPageChange, onPageSizeChange: onPolicyPageSizeChange } = usePagination({
  page: policyPage,
  pageSize: policyPageSize,
  total: policyTotal,
  reload: loadPolicies,
})

const loadStats = async () => {
  try {
    const result = await getToolGovernanceStats()
    stats.value = (result as { data?: GovernanceStats }).data || stats.value
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolGovernance.messages.loadStatsFailed')))
  }
}

const loadAgentPools = async () => {
  try {
    const result = await listSubPoolDefinitions({
      pool_type: 'agent',
      enabled: true,
      current_page: 1,
      page_size: 100,
    })
    agentPools.value = result.data.list || []
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolGovernance.messages.loadPoolsFailed')))
  }
}

const loadDiagnostics = async () => {
  diagnosticsLoading.value = true
  try {
    const result = await getToolRuntimeDiagnostics()
    diagnostics.value = (result as { data?: RuntimeDiagnostics }).data || null
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolGovernance.messages.loadStatsFailed')))
  } finally {
    diagnosticsLoading.value = false
  }
}

const loadInsights = async () => {
  insightsLoading.value = true
  try {
    const result = await getApprovalInsights(insightsDays.value)
    insights.value = (result as { data?: ApprovalInsights }).data || null
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolGovernance.messages.loadInsightsFailed')))
  } finally {
    insightsLoading.value = false
  }
}

const loadAll = async () => {
  await Promise.all([loadPolicies(), loadStats(), loadAgentPools(), loadDiagnostics()])
}

const openCreate = () => {
  editMode.value = false
  editingId.value = ''
  form.value = {
    tool_id: '',
    tool_name: '',
    source_type: 'api_tool',
    risk_level: 'medium',
    allowed_pools: [],
    require_confirmation: true,
    execution_mode: '',
    timeout_kind: '',
    timeout_seconds: undefined,
    cancellation_supported: '',
    max_concurrency: undefined,
    description: '',
  }
  modalVisible.value = true
}

const openEdit = (policy: ToolPolicy) => {
  editMode.value = true
  editingId.value = policy.id
  form.value = {
    tool_id: policy.tool_id,
    tool_name: policy.tool_name,
    source_type: policy.source_type,
    risk_level: policy.risk_level,
    allowed_pools: [...(policy.allowed_pools || [])],
    require_confirmation: policy.require_confirmation !== false,
    execution_mode: (policy.execution_mode || '') as '' | 'inline' | 'worker',
    timeout_kind: (policy.timeout_kind || '') as '' | 'timed' | 'none',
    timeout_seconds:
      policy.timeout_ms != null ? Math.round(policy.timeout_ms / 100) / 10 : undefined,
    cancellation_supported:
      policy.cancellation_supported == null ? '' : policy.cancellation_supported ? 'yes' : 'no',
    max_concurrency: policy.max_concurrency ?? undefined,
    description: policy.description || '',
  }
  modalVisible.value = true
}

const submit = async () => {
  actionLoading.value = true
  try {
    const payload: Record<string, unknown> = { ...form.value }
    delete payload.timeout_seconds
    // 秒 → 毫秒；填了秒数就隐含「限时」，避免与「不限时」并存时语义冲突
    const timeoutSeconds = form.value.timeout_seconds
    payload.timeout_kind =
      timeoutSeconds != null && timeoutSeconds > 0
        ? 'timed'
        : form.value.timeout_kind || null
    payload.timeout_ms =
      timeoutSeconds != null && timeoutSeconds > 0
        ? Math.round(timeoutSeconds * 1000)
        : null
    payload.execution_mode = form.value.execution_mode || null
    payload.cancellation_supported =
      form.value.cancellation_supported === ''
        ? null
        : form.value.cancellation_supported === 'yes'
    payload.max_concurrency = form.value.max_concurrency ?? null
    if (editMode.value) {
      await updateToolPolicy(editingId.value, payload)
      Message.success(t('admin.toolGovernance.messages.updateSuccess'))
    } else {
      await createToolPolicy(payload)
      Message.success(t('admin.toolGovernance.messages.createSuccess'))
    }
    modalVisible.value = false
    await loadAll()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolGovernance.messages.saveFailed')))
  } finally {
    actionLoading.value = false
  }
}

const toggleStatus = async (policy: ToolPolicy, enabled: boolean) => {
  actionLoading.value = true
  try {
    await setToolPolicyStatus(policy.id, enabled)
    Message.success(enabled ? t('admin.toolGovernance.messages.enabled') : t('admin.toolGovernance.messages.disabled'))
    await loadPolicies()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolGovernance.messages.toggleStatusFailed')))
  } finally {
    actionLoading.value = false
  }
}

const remove = async (policy: ToolPolicy) => {
  // 删除不可逆（后端直接物理删除），必须二次确认
  const confirmed = await new Promise<boolean>((resolve) => {
    Modal.warning({
      title: t('admin.toolGovernance.deleteConfirmTitle'),
      content: t('admin.toolGovernance.deleteConfirmContent', { name: policy.tool_name || policy.tool_id }),
      hideCancel: false,
      okText: t('common.actions.confirm'),
      cancelText: t('common.cancel'),
      onOk: () => resolve(true),
      onCancel: () => resolve(false),
      onClose: () => resolve(false),
    })
  })
  if (!confirmed) return
  actionLoading.value = true
  try {
    await deleteToolPolicy(policy.id)
    Message.success(t('admin.toolGovernance.messages.deleteSuccess'))
    await loadAll()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolGovernance.messages.deleteFailed')))
  } finally {
    actionLoading.value = false
  }
}

const openBatchRisk = () => {
  if (!selectedIds.value.length) {
    Message.warning(t('admin.toolGovernance.messages.selectFirst'))
    return
  }
  batchRiskLevel.value = 'medium'
  batchModalVisible.value = true
}

const submitBatchRisk = async () => {
  actionLoading.value = true
  try {
    await batchUpdateRisk(selectedIds.value, batchRiskLevel.value)
    Message.success(t('admin.toolGovernance.messages.batchSuccess'))
    batchModalVisible.value = false
    await loadAll()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolGovernance.messages.batchFailed')))
  } finally {
    actionLoading.value = false
  }
}

const handlePolicySearch = () => {
  filters.value.current_page = 1
  loadPolicies()
}

onMounted(loadAll)
</script>

<template>
  <section class="space-y-6" :class="props.embedded ? '' : 'p-6'">
    <header v-if="!props.embedded">
      <h1 class="text-2xl font-semibold text-gray-900">{{ $t('admin.toolGovernance.title') }}</h1>
      <p class="mt-1 text-sm text-gray-500">{{ $t('admin.toolGovernance.description') }}</p>
    </header>

    <!-- 治理模式状态栏：聚合页由外壳统一渲染 -->
    <GovernanceModeBanner v-if="!props.embedded" />

    <div class="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm leading-6 text-amber-800">
      {{ $t('admin.toolGovernance.observeOnlyHint') }}
    </div>

    <div class="grid gap-4 md:grid-cols-4">
      <article class="rounded-lg border bg-white p-4">
        <p class="text-sm text-gray-500">{{ $t('admin.toolGovernance.stats.total') }}</p>
        <strong class="text-xl">{{ stats.total }}</strong>
      </article>
      <article class="rounded-lg border bg-white p-4">
        <p class="text-sm text-gray-500">{{ $t('admin.toolGovernance.stats.enabledRate') }}</p>
        <strong class="text-xl">{{ enabledRatePercent }}</strong>
      </article>
      <article class="rounded-lg border bg-white p-4">
        <p class="text-sm text-gray-500">{{ $t('admin.toolGovernance.stats.riskDistribution') }}</p>
        <div class="mt-1 flex flex-wrap gap-1">
          <a-tag v-for="[risk, count] in riskEntries" :key="risk" :color="riskColor(risk)" size="small">{{ risk }}: {{ count }}</a-tag>
          <span v-if="!riskEntries.length" class="text-gray-400">-</span>
        </div>
      </article>
      <article class="rounded-lg border bg-white p-4">
        <p class="text-sm text-gray-500">{{ $t('admin.toolGovernance.stats.sourceDistribution') }}</p>
        <div class="mt-1 flex flex-wrap gap-1">
          <a-tag v-for="[source, count] in sourceEntries" :key="source" size="small">{{ source }}: {{ count }}</a-tag>
          <span v-if="!sourceEntries.length" class="text-gray-400">-</span>
        </div>
      </article>
    </div>

    <section class="rounded-lg border bg-white p-4">
      <header class="flex flex-wrap items-center justify-between gap-3">
        <h2 class="text-base font-semibold text-gray-900">{{ $t('admin.toolGovernance.runtimeDiagnostics.title') }}</h2>
        <div class="flex items-center gap-2">
          <span class="text-xs text-gray-500">
            {{ $t('admin.toolGovernance.runtimeDiagnostics.activeWorkers', { n: diagnostics?.active_workers?.length || 0 }) }}
          </span>
          <span v-if="diagnostics?.schedule" class="text-xs text-gray-500">
            {{ $t('admin.toolGovernance.runtimeDiagnostics.schedule', {
              parallel: diagnostics.schedule.parallel_batches,
              fallback: diagnostics.schedule.fallback_serial,
              conflicts: diagnostics.schedule.conflict_batches,
            }) }}
          </span>
          <a-button size="mini" :loading="diagnosticsLoading" @click="loadDiagnostics">
            {{ $t('admin.toolGovernance.runtimeDiagnostics.refresh') }}
          </a-button>
        </div>
      </header>
      <AppTableScroll>
      <a-table
        class="mt-3"
        :data="diagnostics?.tools || []"
        row-key="tool"
        :pagination="false"
        :scroll="{ x: 860 }"
        :bordered="{ wrapper: true, cell: true }"
      >
        <template #empty>{{ $t('admin.toolGovernance.runtimeDiagnostics.empty') }}</template>
        <template #columns>
          <a-table-column :title="$t('admin.toolGovernance.runtimeDiagnostics.columns.tool')" data-index="tool" />
          <a-table-column :title="$t('admin.toolGovernance.runtimeDiagnostics.columns.calls')" data-index="calls" :width="80" />
          <a-table-column :title="$t('admin.toolGovernance.runtimeDiagnostics.columns.success')" data-index="success" :width="80" />
          <a-table-column :title="$t('admin.toolGovernance.runtimeDiagnostics.columns.timeout')" data-index="timeout" :width="80" />
          <a-table-column :title="$t('admin.toolGovernance.runtimeDiagnostics.columns.cancelled')" data-index="cancelled" :width="80" />
          <a-table-column :title="$t('admin.toolGovernance.runtimeDiagnostics.columns.error')" data-index="error" :width="80" />
          <a-table-column :title="$t('admin.toolGovernance.runtimeDiagnostics.columns.avgMs')" data-index="avg_ms" :width="100" />
          <a-table-column :title="$t('admin.toolGovernance.runtimeDiagnostics.columns.maxMs')" data-index="max_ms" :width="100" />
        </template>
      </a-table>
      </AppTableScroll>
      <div class="mt-3">
        <p class="text-xs font-medium text-gray-600">{{ $t('admin.toolGovernance.runtimeDiagnostics.recent') }}</p>
        <div v-if="diagnostics?.recent?.length" class="mt-1 space-y-1">
          <p v-for="item in diagnostics.recent.slice(0, 5)" :key="`${item.at}-${item.tool}`" class="text-xs text-gray-500">
            {{ item.tool }} · {{ item.outcome }} · {{ item.duration_ms }}ms · {{ item.message }}
          </p>
        </div>
        <p v-else class="mt-1 text-xs text-gray-400">{{ $t('admin.toolGovernance.runtimeDiagnostics.noRecent') }}</p>
      </div>
    </section>

    <section class="rounded-lg border bg-white p-4">
      <header class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 class="text-base font-semibold text-gray-900">{{ $t('admin.toolGovernance.insights.title') }}</h2>
          <p class="mt-1 text-sm text-gray-500">{{ $t('admin.toolGovernance.insights.description') }}</p>
        </div>
        <div class="flex items-center gap-2">
          <a-input-number v-model="insightsDays" :min="1" :max="365" style="width: 110px" />
          <a-button :loading="insightsLoading" @click="loadInsights">{{ $t('admin.toolGovernance.insights.analyze') }}</a-button>
        </div>
      </header>
      <a-spin :loading="insightsLoading" class="mt-3 block">
        <div v-if="insights" class="space-y-3">
          <div class="flex flex-wrap gap-2 text-xs text-gray-500">
            <a-tag size="small">{{ $t('admin.toolGovernance.insights.totalRecords') }}: {{ insights.stats.total_records || 0 }}</a-tag>
            <a-tag size="small">{{ $t('admin.toolGovernance.insights.confirmed') }}: {{ insights.stats.total_confirmed || 0 }}</a-tag>
            <a-tag size="small">{{ $t('admin.toolGovernance.insights.denied') }}: {{ insights.stats.total_denied || 0 }}</a-tag>
          </div>
          <div>
            <p class="text-sm font-medium text-gray-700">{{ $t('admin.toolGovernance.insights.proposals') }}</p>
            <div v-if="insights.proposals.length" class="mt-2 divide-y rounded-lg border">
              <div v-for="proposal in insights.proposals" :key="proposal.tool_name" class="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm">
                <div>
                  <span class="font-medium">{{ proposal.tool_name }}</span>
                  <span class="ml-2 text-xs text-gray-400">{{ proposal.suggested_policy }}</span>
                  <p class="mt-0.5 text-xs text-gray-500">{{ proposal.summary }}</p>
                </div>
                <a-tag size="small" color="green">{{ proposal.approved_count }}</a-tag>
              </div>
            </div>
            <p v-else class="mt-2 text-sm text-gray-400">{{ $t('admin.toolGovernance.insights.emptyProposals') }}</p>
          </div>
          <div>
            <p class="text-sm font-medium text-gray-700">{{ $t('admin.toolGovernance.insights.breakers') }}</p>
            <div v-if="insights.circuit_breakers.length" class="mt-2 divide-y rounded-lg border">
              <div v-for="breaker in insights.circuit_breakers" :key="`${breaker.tool_name}-${breaker.signature}`" class="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm">
                <span class="font-medium">{{ breaker.tool_name }}</span>
                <span class="text-xs text-gray-400">{{ breaker.signature }}</span>
                <a-tag size="small" color="red">{{ breaker.denial_count }}</a-tag>
              </div>
            </div>
            <p v-else class="mt-2 text-sm text-gray-400">{{ $t('admin.toolGovernance.insights.emptyBreakers') }}</p>
          </div>
        </div>
        <p v-else class="mt-3 text-sm text-gray-400">{{ $t('admin.toolGovernance.insights.hint') }}</p>
      </a-spin>
    </section>

    <div class="mb-3 flex flex-wrap items-end gap-3">
          <a-input v-model="filters.keyword" :placeholder="$t('admin.toolGovernance.placeholder.keyword')" style="width: 200px" allow-clear />
          <a-select v-model="filters.source_type" :placeholder="$t('admin.toolGovernance.field.sourceType')" style="width: 140px" allow-clear>
            <a-option v-for="s in SOURCE_TYPES" :key="s" :value="s">{{ s }}</a-option>
          </a-select>
          <a-select v-model="filters.risk_level" :placeholder="$t('admin.toolGovernance.field.riskLevel')" style="width: 140px" allow-clear>
            <a-option v-for="r in RISK_LEVELS" :key="r" :value="r">{{ r }}</a-option>
          </a-select>
          <a-button :loading="loading" @click="handlePolicySearch">{{ $t('admin.toolGovernance.search') }}</a-button>
          <a-button :disabled="!canManage || !selectedIds.length" @click="openBatchRisk">{{ $t('admin.toolGovernance.batchRisk') }}</a-button>
          <div class="ml-auto">
            <a-button type="primary" :disabled="!canManage" @click="openCreate">{{ $t('admin.toolGovernance.createPolicy') }}</a-button>
          </div>
        </div>
        <a-spin :loading="loading" class="block">
          <AppTableScroll>
          <div class="overflow-clip rounded-lg border bg-white">
            <a-table
              :scroll="{ x: 1080 }"
              :data="policies"
              row-key="id"
              :row-selection="{ type: 'checkbox', showCheckedAll: true, width: 60 }"
              v-model:selectedKeys="selectedIds"
              :pagination="false"
              :bordered="{ wrapper: true, cell: true }"
            >
              <template #empty>{{ $t('admin.toolGovernance.empty.policies') }}</template>
              <template #columns>
                <a-table-column :title="$t('admin.toolGovernance.field.toolName')" data-index="tool_name">
                  <template #cell="{ record }">
                    <span class="font-medium">{{ record.tool_name || '-' }}</span>
                    <p class="text-xs text-gray-400">{{ record.tool_id }}</p>
                  </template>
                </a-table-column>
                <a-table-column :title="$t('admin.toolGovernance.field.sourceType')" :width="110">
                  <template #cell="{ record }">
                    <a-tooltip
                      :content="record.source_type"
                      :disabled="semanticLabel('tool_source_type', record.source_type, record.source_type) === record.source_type"
                      position="top"
                      mini
                    >
                      <span class="cursor-help">
                        {{ semanticLabel('tool_source_type', record.source_type, record.source_type) }}
                      </span>
                    </a-tooltip>
                  </template>
                </a-table-column>
                <a-table-column :title="$t('admin.toolGovernance.field.riskLevel')" data-index="risk_level" :width="110">
                  <template #cell="{ record }">
                    <a-tag :color="riskColor(record.risk_level)" size="small">
                      {{ semanticLabel('risk_level', record.risk_level, record.risk_level) }}
                    </a-tag>
                  </template>
                </a-table-column>
                <a-table-column :title="$t('admin.toolGovernance.field.allowedPools')" data-index="allowed_pools">
                  <template #cell="{ record }">
                    <a-tag v-for="pool in record.allowed_pools" :key="pool" size="small">{{ pool }}</a-tag>
                    <span v-if="!record.allowed_pools?.length" class="text-gray-400">-</span>
                  </template>
                </a-table-column>
                <a-table-column :title="$t('admin.toolGovernance.executionContractTitle')" :width="180">
                  <template #cell="{ record }">
                    <div class="flex flex-wrap gap-1">
                      <a-tag v-for="tag in contractTags(record)" :key="tag" size="small">{{ tag }}</a-tag>
                      <span v-if="!contractTags(record).length" class="text-gray-400">-</span>
                    </div>
                  </template>
                </a-table-column>
                <a-table-column :title="$t('admin.toolGovernance.field.status')" :width="80">
                  <template #cell="{ record }">
                    <a-switch
                      :model-value="record.enabled"
                      :loading="actionLoading"
                      :disabled="!canManage"
                      @change="(v: string | number | boolean) => toggleStatus(record, Boolean(v))"
                    />
                  </template>
                </a-table-column>
                <a-table-column :title="$t('admin.toolGovernance.field.actions')" :width="160">
                  <template #cell="{ record }">
                    <a-space>
                      <a-button size="mini" :disabled="!canManage" @click="openEdit(record)">{{ $t('admin.toolGovernance.actions.edit') }}</a-button>
                      <a-button size="mini" status="danger" :disabled="!canManage" @click="remove(record)">{{ $t('admin.toolGovernance.actions.delete') }}</a-button>
                    </a-space>
                  </template>
                </a-table-column>
              </template>
            </a-table>
            </div>
            </AppTableScroll>
        </a-spin>
        <div class="mt-3 flex justify-end">
          <AppPagination
            :total="policyTotal"
            :current="filters.current_page"
            :page-size="filters.page_size"
            @change="onPolicyPageChange"
            @page-size-change="onPolicyPageSizeChange"
          />
        </div>

    <a-modal
      v-model:visible="modalVisible"
      :title="editMode ? $t('admin.toolGovernance.editPolicyTitle') : $t('admin.toolGovernance.createPolicyTitle')"
      :ok-loading="actionLoading"
      :mask-closable="false"
      @ok="submit"
    >
      <a-form :model="form" layout="vertical">
        <a-form-item :label="$t('admin.toolGovernance.field.toolId')" field="tool_id">
          <a-input v-model="form.tool_id" :placeholder="$t('admin.toolGovernance.placeholder.toolId')" :disabled="editMode" />
          <p class="mt-1 text-xs text-slate-400">{{ $t('admin.toolGovernance.toolIdHint') }}</p>
        </a-form-item>
        <a-form-item :label="$t('admin.toolGovernance.field.toolName')" field="tool_name">
          <a-input v-model="form.tool_name" :placeholder="$t('admin.toolGovernance.placeholder.toolName')" />
        </a-form-item>
        <a-form-item :label="$t('admin.toolGovernance.field.sourceType')" field="source_type">
          <a-select v-model="form.source_type">
            <a-option v-for="s in SOURCE_TYPES" :key="s" :value="s">{{ s }}</a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="$t('admin.toolGovernance.field.riskLevel')" field="risk_level">
          <a-select v-model="form.risk_level">
            <a-option v-for="r in RISK_LEVELS" :key="r" :value="r">{{ r }}</a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="$t('admin.toolGovernance.field.allowedPools')" field="allowed_pools">
          <a-select v-model="form.allowed_pools" multiple allow-search>
            <a-option v-for="pool in agentPoolOptions" :key="pool.value" :value="pool.value">
              {{ pool.label }}
            </a-option>
          </a-select>
          <p class="mt-1 text-xs text-slate-400">{{ $t('admin.toolGovernance.allowedPoolsHint') }}</p>
        </a-form-item>
        <a-form-item :label="$t('admin.toolGovernance.field.requireConfirmation')">
          <a-switch v-model="form.require_confirmation" />
          <p class="mt-1 text-xs text-slate-400">{{ $t('admin.toolGovernance.requireConfirmationHint') }}</p>
        </a-form-item>
        <a-divider class="!my-2">{{ $t('admin.toolGovernance.executionContractTitle') }}</a-divider>
        <a-form-item :label="$t('admin.toolGovernance.field.executionMode')">
          <a-select v-model="form.execution_mode">
            <a-option value="">{{ $t('admin.toolGovernance.options.inherit') }}</a-option>
            <a-option value="inline">{{ $t('admin.toolGovernance.options.inline') }}</a-option>
            <a-option value="worker">{{ $t('admin.toolGovernance.options.worker') }}</a-option>
          </a-select>
          <p class="mt-1 text-xs text-slate-400">{{ $t('admin.toolGovernance.executionModeHint') }}</p>
        </a-form-item>
        <a-form-item :label="$t('admin.toolGovernance.field.timeoutKind')">
          <a-select v-model="form.timeout_kind">
            <a-option value="">{{ $t('admin.toolGovernance.options.inherit') }}</a-option>
            <a-option value="timed">{{ $t('admin.toolGovernance.options.timed') }}</a-option>
            <a-option value="none">{{ $t('admin.toolGovernance.options.none') }}</a-option>
          </a-select>
          <p class="mt-1 text-xs text-slate-400">{{ $t('admin.toolGovernance.timeoutHint') }}</p>
        </a-form-item>
        <a-form-item :label="$t('admin.toolGovernance.field.timeoutSeconds')">
          <a-input-number
            v-model="form.timeout_seconds"
            :min="0.1"
            :precision="1"
            :placeholder="$t('admin.toolGovernance.placeholder.timeoutSeconds')"
            class="w-full"
          />
        </a-form-item>
        <a-form-item :label="$t('admin.toolGovernance.field.cancellation')">
          <a-select v-model="form.cancellation_supported">
            <a-option value="">{{ $t('admin.toolGovernance.options.inherit') }}</a-option>
            <a-option value="yes">{{ $t('admin.toolGovernance.options.yes') }}</a-option>
            <a-option value="no">{{ $t('admin.toolGovernance.options.no') }}</a-option>
          </a-select>
          <p class="mt-1 text-xs text-slate-400">{{ $t('admin.toolGovernance.cancellationHint') }}</p>
        </a-form-item>
        <a-form-item :label="$t('admin.toolGovernance.field.maxConcurrency')">
          <a-input-number
            v-model="form.max_concurrency"
            :min="1"
            :max="64"
            :precision="0"
            :placeholder="$t('admin.toolGovernance.placeholder.maxConcurrency')"
            class="w-full"
          />
          <p class="mt-1 text-xs text-slate-400">{{ $t('admin.toolGovernance.maxConcurrencyHint') }}</p>
        </a-form-item>
        <a-form-item :label="$t('admin.toolGovernance.form.description')" field="description">
          <a-input v-model="form.description" :placeholder="$t('admin.toolGovernance.placeholder.description')" />
        </a-form-item>
      </a-form>
    </a-modal>

    <a-modal
      v-model:visible="batchModalVisible"
      :title="$t('admin.toolGovernance.batchModal.title')"
      :ok-loading="actionLoading"
      :mask-closable="false"
      @ok="submitBatchRisk"
    >
      <p class="mb-3 text-sm text-gray-500">{{ $t('admin.toolGovernance.batchModal.description', { count: selectedIds.length }) }}</p>
      <a-select v-model="batchRiskLevel">
        <a-option v-for="r in RISK_LEVELS" :key="r" :value="r">{{ r }}</a-option>
      </a-select>
    </a-modal>
  </section>
</template>
