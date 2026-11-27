<script setup lang="ts">
/**
 * 自进化审批（/admin/evolution/approvals）。
 *
 * App 创建提案与工具获取提案统一在这里审批（PC 入口）：
 * - App 提案通过 → 创建并发布平台 App（后端 create_and_publish_platform_agent）；
 * - 工具提案通过 → 启用/安装候选并进入观察期。
 * 移动端管理收件箱仍是同一后端接口的移动入口。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { Message } from '@arco-design/web-vue'

import AdminMetricCard from '@/admin/components/AdminMetricCard.vue'
import AdminMetricGrid from '@/admin/components/AdminMetricGrid.vue'
import AdminPageHero from '@/admin/components/AdminPageHero.vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppModal from '@/shared/components/AppModal.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { usePagination } from '@/shared/hooks/use-pagination'
import { useAdminStore } from '@/shared/stores/admin'
import { getErrorMessage } from '@/shared/utils/error'
import { formatTimestamp } from '@/shared/utils/time-formatter'
import {
  approveAgentProposal,
  listAgentProposals,
  rejectAgentProposal,
  type AgentCreationProposal,
} from '@/admin/services/admin-agent-proposals'
import {
  approveToolProposal,
  listToolProposals,
  rejectToolProposal,
  type ToolProposal,
} from '@/admin/services/admin-tool-market'

type RowKind = 'agent' | 'tool'
type TypeFilter = 'all' | RowKind
type StatusFilter = 'pending' | 'all'

interface Row {
  kind: RowKind
  id: string
  title: string
  source: string
  status: string
  createdAt: number
  search: string
  raw: AgentCreationProposal | ToolProposal
}

const { t } = useI18n()
const route = useRoute()
const adminStore = useAdminStore()

const PAGE_SIZE = 10
const initialType = String(route.query.type || '')
const typeFilter = ref<TypeFilter>(
  initialType === 'agent_proposal' ? 'agent' : initialType === 'tool_proposal' ? 'tool' : 'all',
)
const statusFilter = ref<StatusFilter>('pending')
const keyword = ref('')
const page = ref(1)
const pageSize = ref(PAGE_SIZE)

const loading = ref(false)
const error = ref('')
const agentProposals = ref<AgentCreationProposal[]>([])
const toolProposals = ref<ToolProposal[]>([])

const approveTarget = ref<Row | null>(null)
const approveLoading = ref(false)
const rejectTarget = ref<Row | null>(null)
const rejectReason = ref('')
const rejectLoading = ref(false)
const detailTarget = ref<Row | null>(null)

const statusOptions = computed(() => [
  { value: 'pending', label: t('admin.evolutionApprovals.statusPending') },
  { value: 'all', label: t('admin.evolutionApprovals.statusAll') },
])

const canApproveAgent = computed(() => adminStore.hasPermission('app:update'))
const canApproveTool = computed(() => adminStore.hasPermission('tool_governance:manage'))
const canAct = (row: Row) =>
  row.kind === 'agent' ? canApproveAgent.value : canApproveTool.value

const statusLabel = (status: string) => {
  const key = `admin.evolutionApprovals.status.${status}`
  const text = t(key)
  return text === key ? status : text
}

const statusVariant = (status: string) => {
  if (status === 'pending') return 'warning'
  if (status === 'rejected' || status === 'rolled_back' || status === 'failed') return 'danger'
  if (status === 'auto_approved' || status === 'approved' || status === 'applied' || status === 'created') return 'success'
  return 'neutral'
}

const draftOf = (raw: AgentCreationProposal) =>
  (raw.draft_config || {}) as Record<string, unknown>
const draftTools = (raw: AgentCreationProposal) => {
  const tools = draftOf(raw).tools
  return Array.isArray(tools) ? tools.length : 0
}
const draftKnowledgeBases = (raw: AgentCreationProposal) => {
  const ids = draftOf(raw).knowledge_base_ids
  return Array.isArray(ids) ? ids.length : 0
}
const draftSkillRefs = (raw: AgentCreationProposal) => {
  const refs = draftOf(raw).skill_refs
  return Array.isArray(refs) ? refs : []
}

const agentRows = computed<Row[]>(() =>
  agentProposals.value.map((item) => {
    const draft = draftOf(item)
    const name = String(draft.name || '').trim()
    return {
      kind: 'agent',
      id: item.id,
      title: item.requirement || name || t('admin.evolutionApprovals.typeAgent'),
      source: item.proposer_agent || '',
      status: item.status,
      createdAt: Number(item.created_at || 0) * 1000,
      search: [item.requirement, name, item.proposer_agent].join(' '),
      raw: item,
    }
  }),
)

const toolRows = computed<Row[]>(() =>
  toolProposals.value.map((item) => ({
    kind: 'tool',
    id: item.id,
    title: item.gap_descriptor || item.gap_key || t('admin.evolutionApprovals.typeTool'),
    source: item.selected_candidate?.title || item.selected_candidate?.source || '',
    status: item.status,
    createdAt: Number(item.created_at || 0) * 1000,
    search: [
      item.gap_descriptor,
      item.gap_key,
      item.selected_candidate?.title,
      item.selected_candidate?.source,
    ].join(' '),
    raw: item,
  })),
)

const filteredRows = computed(() => {
  const type = typeFilter.value
  const kw = keyword.value.trim().toLowerCase()
  return [...agentRows.value, ...toolRows.value]
    .filter((row) => type === 'all' || row.kind === type)
    .filter((row) => !kw || row.search.toLowerCase().includes(kw))
    .sort((left, right) => right.createdAt - left.createdAt)
})

const { onPageChange, onPageSizeChange } = usePagination({
  page,
  pageSize,
  total: computed(() => filteredRows.value.length),
  reload: () => {},
})

const pagedRows = computed(() =>
  filteredRows.value.slice((page.value - 1) * pageSize.value, page.value * pageSize.value),
)

const pendingAgentCount = computed(
  () => agentProposals.value.filter((item) => item.status === 'pending').length,
)
const pendingToolCount = computed(
  () => toolProposals.value.filter((item) => item.status === 'pending').length,
)

const load = async () => {
  loading.value = true
  error.value = ''
  const status = statusFilter.value === 'pending' ? 'pending' : ''
  const [agentResult, toolResult] = await Promise.allSettled([
    listAgentProposals({ status, current_page: 1, page_size: 100 }),
    listToolProposals({ status, current_page: 1, page_size: 100 }),
  ])
  if (agentResult.status === 'fulfilled') {
    const payload = agentResult.value as unknown as {
      data?: { list?: AgentCreationProposal[] }
    }
    agentProposals.value = payload.data?.list || []
  } else {
    agentProposals.value = []
  }
  if (toolResult.status === 'fulfilled') {
    const payload = toolResult.value as unknown as {
      data?: { list?: ToolProposal[] }
    }
    toolProposals.value = payload.data?.list || []
  } else {
    toolProposals.value = []
  }
  if (agentResult.status === 'rejected' || toolResult.status === 'rejected') {
    error.value = t('admin.evolutionApprovals.loadFailed')
  }
  loading.value = false
}

watch(statusFilter, () => {
  page.value = 1
  void load()
})
watch([typeFilter, keyword], () => {
  page.value = 1
})

const closeApprove = () => {
  approveTarget.value = null
}
const closeReject = () => {
  rejectTarget.value = null
}
const closeDetail = () => {
  detailTarget.value = null
}

const openApprove = (row: Row) => {
  if (!canAct(row)) {
    Message.warning(t('admin.evolutionApprovals.noPermission'))
    return
  }
  approveTarget.value = row
}

const confirmApprove = async () => {
  const row = approveTarget.value
  if (!row) return
  approveLoading.value = true
  try {
    if (row.kind === 'agent') {
      await approveAgentProposal(row.id)
    } else {
      await approveToolProposal(row.id)
    }
    Message.success(t('admin.evolutionApprovals.approveSuccess'))
    approveTarget.value = null
    await load()
  } catch (err) {
    Message.error(getErrorMessage(err, t('admin.evolutionApprovals.actionFailed')))
  } finally {
    approveLoading.value = false
  }
}

const openReject = (row: Row) => {
  if (!canAct(row)) {
    Message.warning(t('admin.evolutionApprovals.noPermission'))
    return
  }
  rejectTarget.value = row
  rejectReason.value = ''
}

const confirmReject = async () => {
  const row = rejectTarget.value
  if (!row) return
  rejectLoading.value = true
  try {
    const reason = rejectReason.value.trim()
    if (row.kind === 'agent') {
      await rejectAgentProposal(row.id, reason)
    } else {
      await rejectToolProposal(row.id, reason)
    }
    Message.success(t('admin.evolutionApprovals.rejectSuccess'))
    rejectTarget.value = null
    await load()
  } catch (err) {
    Message.error(getErrorMessage(err, t('admin.evolutionApprovals.actionFailed')))
  } finally {
    rejectLoading.value = false
  }
}

const openDetail = (row: Row) => {
  detailTarget.value = row
}

const formatCreatedAt = (value: number) => formatTimestamp(value / 1000)

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="evo-approvals">
    <AdminPageHero
      :kicker="t('admin.evolutionApprovals.kicker')"
      :title="t('admin.evolutionApprovals.title')"
      :description="t('admin.evolutionApprovals.description')"
    >
      <template #actions>
        <AppButton variant="primary" :loading="loading" @click="load">
          {{ t('admin.evolutionApprovals.refresh') }}
        </AppButton>
      </template>
    </AdminPageHero>

    <p v-if="error" class="evo-approvals__error">{{ error }}</p>

    <AdminMetricGrid>
      <AdminMetricCard
        :label="t('admin.evolutionApprovals.metricAgent')"
        :value="String(pendingAgentCount)"
      />
      <AdminMetricCard
        :label="t('admin.evolutionApprovals.metricTool')"
        :value="String(pendingToolCount)"
      />
    </AdminMetricGrid>

    <section class="panel">
      <div class="panel__head">
        <h3 class="panel__title">{{ t('admin.evolutionApprovals.listTitle') }}</h3>
        <span class="panel__count">
          {{ t('admin.evolutionApprovals.listTotal', { total: filteredRows.length }) }}
        </span>
      </div>

      <div class="toolbar">
        <div class="filter-group">
          <span class="filter-label">{{ t('admin.evolutionApprovals.typeLabel') }}</span>
          <div class="filters">
            <AppButton
              v-for="option in (['all', 'agent', 'tool'] as TypeFilter[])"
              :key="option"
              :variant="typeFilter === option ? 'primary' : 'text'"
              size="small"
              @click="typeFilter = option"
            >
              {{
                option === 'all'
                  ? t('admin.evolutionApprovals.typeAll')
                  : option === 'agent'
                    ? t('admin.evolutionApprovals.typeAgent')
                    : t('admin.evolutionApprovals.typeTool')
              }}
            </AppButton>
          </div>
        </div>
        <div class="filter-group">
          <span class="filter-label">{{ t('admin.evolutionApprovals.statusLabel') }}</span>
          <a-select
            v-model="statusFilter"
            class="status-select"
            :options="statusOptions"
            size="small"
          />
        </div>
        <a-input
          v-model="keyword"
          class="search"
          :placeholder="t('admin.evolutionApprovals.searchPlaceholder')"
          allow-clear
        />
      </div>

      <div v-if="loading" class="evo-approvals__loading">
        <a-spin />
      </div>

      <ol v-else-if="pagedRows.length" class="proposal-list">
        <li v-for="row in pagedRows" :key="`${row.kind}-${row.id}`" class="proposal-row">
          <div class="proposal-row__main">
            <div class="proposal-row__title-line">
              <AppTag :variant="row.kind === 'agent' ? 'brand' : 'info'" size="small">
                {{
                  row.kind === 'agent'
                    ? t('admin.evolutionApprovals.tagAgent')
                    : t('admin.evolutionApprovals.tagTool')
                }}
              </AppTag>
              <span class="proposal-row__title" :title="row.title">{{ row.title }}</span>
              <AppTag :variant="statusVariant(row.status)" size="small">
                {{ statusLabel(row.status) }}
              </AppTag>
            </div>
            <div class="proposal-row__meta">
              <span v-if="row.source">{{ t('admin.evolutionApprovals.sourceLabel') }}：{{ row.source }}</span>
              <span>{{ formatCreatedAt(row.createdAt) }}</span>
            </div>
          </div>
          <div class="proposal-row__actions">
            <AppButton variant="text" size="small" @click="openDetail(row)">
              {{ t('admin.evolutionApprovals.detail') }}
            </AppButton>
            <template v-if="row.status === 'pending'">
              <AppButton variant="primary" size="small" @click="openApprove(row)">
                {{ t('admin.evolutionApprovals.approve') }}
              </AppButton>
              <AppButton variant="text" status="danger" size="small" @click="openReject(row)">
                {{ t('admin.evolutionApprovals.reject') }}
              </AppButton>
            </template>
          </div>
        </li>
      </ol>

      <div v-else class="evo-approvals__empty">
        <p class="evo-approvals__empty-title">{{ t('admin.evolutionApprovals.listEmpty') }}</p>
        <p class="evo-approvals__empty-hint">{{ t('admin.evolutionApprovals.listEmptyHint') }}</p>
      </div>

      <AppPagination
        v-if="filteredRows.length > 0"
        :total="filteredRows.length"
        :current="page"
        :page-size="pageSize"
        align="end"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
    </section>

    <p class="evo-approvals__footnote">{{ t('admin.evolutionApprovals.footnote') }}</p>

    <!-- 批准确认 -->
    <AppModal
      :visible="Boolean(approveTarget)"
      :title="
        approveTarget?.kind === 'agent'
          ? t('admin.evolutionApprovals.approveAgentTitle')
          : t('admin.evolutionApprovals.approveToolTitle')
      "
      :confirm-text="t('admin.evolutionApprovals.approve')"
      :cancel-text="t('admin.evolutionApprovals.cancel')"
      :loading="approveLoading"
      @update:visible="(value: boolean) => { if (!value) closeApprove() }"
      @confirm="confirmApprove"
    >
      <p class="modal-text">
        {{
          approveTarget?.kind === 'agent'
            ? t('admin.evolutionApprovals.approveAgentContent')
            : t('admin.evolutionApprovals.approveToolContent')
        }}
      </p>
    </AppModal>

    <!-- 驳回 -->
    <AppModal
      :visible="Boolean(rejectTarget)"
      :title="t('admin.evolutionApprovals.rejectTitle')"
      :confirm-text="t('admin.evolutionApprovals.reject')"
      :cancel-text="t('admin.evolutionApprovals.cancel')"
      :loading="rejectLoading"
      @update:visible="(value: boolean) => { if (!value) closeReject() }"
      @confirm="confirmReject"
    >
      <p class="modal-label">{{ t('admin.evolutionApprovals.rejectReason') }}</p>
      <a-textarea
        v-model="rejectReason"
        :placeholder="t('admin.evolutionApprovals.rejectPlaceholder')"
        :auto-size="{ minRows: 3, maxRows: 6 }"
      />
    </AppModal>

    <!-- 详情 -->
    <AppModal
      :visible="Boolean(detailTarget)"
      :title="t('admin.evolutionApprovals.detailTitle')"
      hide-footer
      :width="'min(720px, 92vw)'"
      @update:visible="(value: boolean) => { if (!value) closeDetail() }"
    >
      <template v-if="detailTarget">
        <template v-if="detailTarget.kind === 'agent'">
          <p class="detail-label">{{ t('admin.evolutionApprovals.requirement') }}</p>
          <p class="detail-text">{{ (detailTarget.raw as AgentCreationProposal).requirement }}</p>
          <dl class="detail-grid">
            <div>
              <dt>{{ t('admin.evolutionApprovals.draftName') }}</dt>
              <dd>{{ String(draftOf(detailTarget.raw as AgentCreationProposal).name || '—') }}</dd>
            </div>
            <div>
              <dt>{{ t('admin.evolutionApprovals.draftDescription') }}</dt>
              <dd>{{ String(draftOf(detailTarget.raw as AgentCreationProposal).description || '—') }}</dd>
            </div>
            <div>
              <dt>{{ t('admin.evolutionApprovals.toolCount', { count: draftTools(detailTarget.raw as AgentCreationProposal) }) }}</dt>
              <dd>{{ t('admin.evolutionApprovals.kbCount', { count: draftKnowledgeBases(detailTarget.raw as AgentCreationProposal) }) }}</dd>
            </div>
            <div v-if="draftSkillRefs(detailTarget.raw as AgentCreationProposal).length">
              <dt>{{ t('admin.evolutionApprovals.skillEvidence') }}</dt>
              <dd>
                <span
                  v-for="ref in draftSkillRefs(detailTarget.raw as AgentCreationProposal)"
                  :key="String(ref.skill_id || ref.name)"
                  class="mr-2"
                >
                  {{ ref.name || ref.skill_id }}
                  <span v-if="ref.source_owners" class="text-xs text-gray-400">
                    （{{ t('admin.evolutionApprovals.skillOwners', { count: ref.source_owners }) }}）
                  </span>
                </span>
              </dd>
            </div>
            <div>
              <dt>{{ t('admin.evolutionApprovals.similarAgents') }}</dt>
              <dd>{{ (detailTarget.raw as AgentCreationProposal).similar_agents?.length || 0 }}</dd>
            </div>
          </dl>
        </template>
        <template v-else>
          <p class="detail-label">{{ t('admin.evolutionApprovals.gap') }}</p>
          <p class="detail-text">{{ (detailTarget.raw as ToolProposal).gap_descriptor || '—' }}</p>
          <dl class="detail-grid">
            <div>
              <dt>{{ t('admin.evolutionApprovals.tierLabel') }}</dt>
              <dd>{{ (detailTarget.raw as ToolProposal).approval_tier || '—' }}</dd>
            </div>
            <div>
              <dt>{{ t('admin.evolutionApprovals.riskLabel') }}</dt>
              <dd>{{ (detailTarget.raw as ToolProposal).risk_level || '—' }}</dd>
            </div>
            <div>
              <dt>{{ t('admin.evolutionApprovals.candidate') }}</dt>
              <dd>
                {{
                  (detailTarget.raw as ToolProposal).selected_candidate?.title ||
                  (detailTarget.raw as ToolProposal).selected_candidate?.source ||
                  '—'
                }}
              </dd>
            </div>
            <div>
              <dt>{{ t('admin.evolutionApprovals.observation', { time: (detailTarget.raw as ToolProposal).observation_until ? formatCreatedAt(Number((detailTarget.raw as ToolProposal).observation_until)) : '—' }) }}</dt>
              <dd>{{ (detailTarget.raw as ToolProposal).observation_result || '—' }}</dd>
            </div>
          </dl>
        </template>
      </template>
    </AppModal>
  </section>
</template>

<style scoped>
.evo-approvals {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.evo-approvals__error {
  margin: 0;
  color: var(--aicss-danger);
  font-size: 13px;
}

.panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-lg);
  background: var(--aicss-surface);
}

.panel__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}

.panel__title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--aicss-text);
}

.panel__count {
  font-size: 12px;
  color: var(--aicss-muted);
}

.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}

.filter-group {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.filter-group + .filter-group {
  padding-left: 16px;
  border-left: 1px solid var(--aicss-border);
}
.filter-label {
  flex: none;
  font-size: 12px;
  color: var(--aicss-muted);
  white-space: nowrap;
}
.filters {
  display: flex;
  align-items: center;
  gap: 4px;
}
.status-select {
  width: 132px;
}

.search {
  min-width: 220px;
  margin-left: auto;
}

.proposal-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.proposal-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 10px 12px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-bg-subtle);
}

.proposal-row__main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.proposal-row__title-line {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.proposal-row__title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 500;
  color: var(--aicss-text);
}

.proposal-row__meta {
  display: flex;
  gap: 12px;
  font-size: 12px;
  color: var(--aicss-muted);
}

.proposal-row__actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
}

.evo-approvals__loading,
.evo-approvals__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 32px 0;
}

.evo-approvals__empty-title {
  margin: 0;
  font-size: 14px;
  color: var(--aicss-text);
}

.evo-approvals__empty-hint,
.evo-approvals__footnote {
  margin: 0;
  font-size: 12px;
  color: var(--aicss-muted);
}

.modal-text,
.modal-label {
  margin: 0 0 8px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--aicss-text);
}

.detail-label {
  margin: 0 0 4px;
  font-size: 12px;
  color: var(--aicss-muted);
}

.detail-text {
  margin: 0 0 12px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--aicss-text);
  white-space: pre-wrap;
}

.detail-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 12px;
  margin: 0;
}

.detail-grid dt {
  font-size: 12px;
  color: var(--aicss-muted);
}

.detail-grid dd {
  margin: 2px 0 0;
  font-size: 13px;
  color: var(--aicss-text);
  word-break: break-word;
}
</style>
