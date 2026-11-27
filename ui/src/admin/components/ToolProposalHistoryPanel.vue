<script setup lang="ts">
/**
 * 工具目录 · 获取提案页签：缺工具信号 → 获取提案 → 安装/回滚。
 *
 * 指标卡直接回答「多少待审批、多少自动通过、多少已安装、多少回滚」；
 * 缺口簇从一排 tag 改成可读列表（描述 + 出现次数 + 涉及账号）；
 * 提案卡把档位/风险语义化，回滚操作加二次确认（防误撤线上工具）。
 */
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'

import AdminMetricCard from '@/admin/components/AdminMetricCard.vue'
import AdminMetricGrid from '@/admin/components/AdminMetricGrid.vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { semanticLabel } from '@/admin/utils/semantic-labels'
import { formatNumber } from '@/admin/utils/number-format'
import { formatTimestamp } from '@/shared/utils/time-formatter'
import { getErrorMessage } from '@/shared/utils/error'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import {
  getToolProposalStats,
  listCapabilityGaps,
  listToolProposals,
  rollbackToolProposal,
} from '@/admin/services/admin-tool-market'

interface AcquisitionCandidate {
  source?: string
  action?: string
  title?: string
  external_id?: string
}

interface ToolProposal {
  id: string
  status: string
  gap_key: string
  gap_descriptor: string
  approval_tier: string
  risk_level: string
  decision_reason: string
  selected_candidate: AcquisitionCandidate
  observation_until: number | null
  observation_result: string
  rollback_reason: string
  created_at: number | null
}

interface GapCluster {
  gap_key: string
  descriptor: string
  count: number
  accounts: number
}

const { t } = useI18n()

const loading = ref(true)
const acting = ref('')
const items = ref<ToolProposal[]>([])
const gaps = ref<GapCluster[]>([])
const stats = ref<{
  status_distribution: Record<string, number>
  tier_distribution: Record<string, number>
} | null>(null)

const filters = reactive({ keyword: '', status: '', tier: '' })
const paginator = ref({ current_page: 1, page_size: 20, total_record: 0 })
const { page, pageSize } = paginationFromState(paginator)

const statusOptions = computed(() =>
  ['pending', 'auto_approved', 'approved', 'applied', 'rejected', 'rolled_back', 'denied_duplicate'].map(
    (value) => ({ value, label: t(`admin.toolMarket.proposal.status.${value}`) }),
  ),
)
const tierOptions = computed(() =>
  ['A', 'B', 'C', 'D'].map((value) => ({ value, label: t(`admin.toolMarket.proposal.tier.${value}`) })),
)

const metricCards = computed(() => {
  const distribution = stats.value?.status_distribution || {}
  return [
    {
      key: 'pending',
      label: t('admin.toolMarket.proposal.stats.pending'),
      value: formatNumber(distribution.pending ?? 0),
    },
    {
      key: 'auto_approved',
      label: t('admin.toolMarket.proposal.stats.autoApproved'),
      value: formatNumber(distribution.auto_approved ?? 0),
    },
    {
      key: 'applied',
      label: t('admin.toolMarket.proposal.stats.applied'),
      value: formatNumber(distribution.applied ?? 0),
    },
    {
      key: 'rolled_back',
      label: t('admin.toolMarket.proposal.stats.rolledBack'),
      value: formatNumber(distribution.rolled_back ?? 0),
    },
  ]
})

const load = async () => {
  loading.value = true
  try {
    const resp = await listToolProposals({
      current_page: paginator.value.current_page,
      page_size: paginator.value.page_size,
      keyword: filters.keyword,
      status: filters.status,
      tier: filters.tier,
    })
    items.value = (resp.data?.list || []) as ToolProposal[]
    paginator.value.total_record = resp.data?.paginator?.total_record || 0
    stats.value = (await getToolProposalStats()).data
    const gapResp = await listCapabilityGaps({ days: 14, min_count: 1, limit: 8 })
    gaps.value = (gapResp.data?.list || []) as GapCluster[]
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolMarket.proposal.loadFailed')))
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

// 搜索防抖：输入即查，不需要再点按钮
let keywordTimer: ReturnType<typeof setTimeout> | null = null
watch(
  () => filters.keyword,
  () => {
    if (keywordTimer) clearTimeout(keywordTimer)
    keywordTimer = setTimeout(() => {
      page.value = 1
      void load()
    }, 300)
  },
)

onUnmounted(() => {
  if (keywordTimer) clearTimeout(keywordTimer)
})

const onFilterChange = () => {
  page.value = 1
  void load()
}

const rollback = async (item: ToolProposal) => {
  acting.value = item.id
  try {
    await rollbackToolProposal(item.id, 'admin rollback')
    Message.success(t('admin.toolMarket.proposal.rollbackSuccess'))
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.toolMarket.proposal.loadFailed')))
  } finally {
    acting.value = ''
  }
}

const tierVariant = (tier: string): 'success' | 'info' | 'warning' | 'danger' | 'neutral' => {
  if (tier === 'A') return 'success'
  if (tier === 'B') return 'info'
  if (tier === 'C') return 'warning'
  if (tier === 'D') return 'danger'
  return 'neutral'
}

const statusVariant = (status: string): 'success' | 'warning' | 'danger' | 'neutral' => {
  if (status === 'applied' || status === 'approved') return 'success'
  if (status === 'rejected' || status === 'rolled_back' || status === 'denied_duplicate') return 'danger'
  if (status === 'pending') return 'warning'
  return 'neutral'
}

const riskVariant = (risk: string): 'danger' | 'warning' | 'neutral' => {
  if (risk === 'high' || risk === 'sensitive' || risk === 'dangerous') return 'danger'
  if (risk === 'medium') return 'warning'
  return 'neutral'
}

const observationText = (item: ToolProposal): string => {
  if (!item.observation_until) return t('admin.toolMarket.proposal.observationNone')
  const time = formatTimestamp(item.observation_until)
  const active = !item.observation_result && item.observation_until * 1000 > Date.now()
  return active
    ? t('admin.toolMarket.proposal.observationActive', { time })
    : t('admin.toolMarket.proposal.observationUntil', { time })
}

const canRollback = (item: ToolProposal) => item.status === 'applied' && !item.observation_result

onMounted(load)
</script>

<template>
  <div class="thp">
    <AdminMetricGrid>
      <AdminMetricCard
        v-for="card in metricCards"
        :key="card.key"
        :label="card.label"
        :value="card.value"
      />
    </AdminMetricGrid>

    <section v-if="gaps.length" class="panel">
      <div class="panel__head">
        <div>
          <h3 class="panel__title">{{ t('admin.toolMarket.proposal.gapTitle') }}</h3>
          <p class="panel__desc">{{ t('admin.toolMarket.proposal.subtitle') }}</p>
        </div>
        <router-link to="/admin/evolution/approvals?type=tool_proposal" class="panel-link">
          {{ t('admin.toolMarket.proposal.approvalLink') }}
        </router-link>
      </div>
      <ul class="gap-list">
        <li v-for="gap in gaps" :key="gap.gap_key" class="gap-row">
          <span class="gap-name" :title="gap.gap_key">{{ gap.descriptor || gap.gap_key }}</span>
          <span class="gap-meta">{{ formatNumber(gap.count) }}</span>
          <span class="gap-meta">
            {{ t('admin.toolMarket.proposal.gapAccounts', { count: formatNumber(gap.accounts) }) }}
          </span>
        </li>
      </ul>
    </section>

    <section class="panel">
      <div class="toolbar">
        <a-input
          v-model="filters.keyword"
          allow-clear
          :style="{ width: '260px' }"
          :placeholder="t('admin.toolMarket.proposal.filters.keyword')"
        />
        <a-select
          v-model="filters.status"
          allow-clear
          :style="{ width: '150px' }"
          :placeholder="t('admin.toolMarket.proposal.filters.statusAll')"
          @change="onFilterChange"
        >
          <a-option v-for="opt in statusOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
        <a-select
          v-model="filters.tier"
          allow-clear
          :style="{ width: '150px' }"
          :placeholder="t('admin.toolMarket.proposal.filters.tierAll')"
          @change="onFilterChange"
        >
          <a-option v-for="opt in tierOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
        <AppButton variant="outline" :loading="loading" @click="load">
          {{ t('admin.toolMarket.actions.refresh') }}
        </AppButton>
      </div>

      <a-spin :loading="loading" class="block">
        <div v-if="items.length" class="proposal-list">
          <article v-for="item in items" :key="item.id" class="proposal-card">
            <header class="proposal-head">
              <div class="proposal-title-line">
                <h4 class="proposal-title" :title="item.gap_descriptor || item.gap_key">
                  {{ item.gap_descriptor || item.gap_key }}
                </h4>
                <AppTag :variant="tierVariant(item.approval_tier)">
                  {{ t(`admin.toolMarket.proposal.tier.${item.approval_tier}`) }}
                </AppTag>
                <AppTag :variant="statusVariant(item.status)">
                  {{ t(`admin.toolMarket.proposal.status.${item.status}`) }}
                </AppTag>
                <AppTag v-if="item.risk_level" :variant="riskVariant(item.risk_level)">
                  {{ t('admin.toolMarket.proposal.riskLevel') }}：{{ semanticLabel('risk_level', item.risk_level, item.risk_level) }}
                </AppTag>
              </div>
            </header>

            <div class="proposal-body">
              <div v-if="item.decision_reason" class="proposal-line">
                <span class="proposal-label">{{ t('admin.toolMarket.proposal.decisionReason') }}</span>
                <span class="proposal-value">{{ item.decision_reason }}</span>
              </div>
              <div v-if="item.selected_candidate?.title" class="proposal-line">
                <span class="proposal-label">{{ item.selected_candidate.title }}</span>
                <code v-if="item.selected_candidate.external_id" class="proposal-code">
                  {{ item.selected_candidate.external_id }}
                </code>
              </div>
              <div class="proposal-line">
                <span class="proposal-label">{{ t('admin.toolMarket.proposal.observationLabel') }}</span>
                <span class="proposal-value">{{ observationText(item) }}</span>
              </div>
              <div v-if="item.rollback_reason" class="proposal-line">
                <span class="proposal-label">{{ t('admin.toolMarket.proposal.actions.rollback') }}</span>
                <span class="proposal-value is-danger">{{ item.rollback_reason }}</span>
              </div>
            </div>

            <div v-if="canRollback(item)" class="proposal-actions">
              <a-popconfirm
                :title="t('admin.toolMarket.proposal.rollbackConfirmTitle')"
                :content="t('admin.toolMarket.proposal.rollbackConfirmContent')"
                @ok="rollback(item)"
              >
                <AppButton variant="danger" size="small" :loading="acting === item.id">
                  {{ t('admin.toolMarket.proposal.actions.rollback') }}
                </AppButton>
              </a-popconfirm>
            </div>
          </article>
        </div>

        <div v-else-if="!loading" class="empty-state">
          <a-empty :description="t('admin.toolMarket.proposal.empty')" />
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
  </div>
</template>

<style scoped>
.thp {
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
.panel-link {
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-accent-text);
  text-decoration: none;
}
.panel-link:hover {
  text-decoration: underline;
}

/* 缺口簇 */
.gap-list {
  list-style: none;
  margin: 14px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.gap-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--aicss-surface-2);
  font-size: 12px;
}
.gap-name {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aicss-text);
  font-weight: 600;
}
.gap-meta {
  flex: 0 0 auto;
  color: var(--aicss-muted);
  font-variant-numeric: tabular-nums;
}

/* 工具行 */
.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}

/* 提案卡 */
.proposal-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.proposal-card {
  padding: 14px 16px;
  border-radius: 14px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  transition: border-color 0.15s ease;
}
.proposal-card:hover {
  border-color: color-mix(in srgb, var(--aicss-accent) 38%, var(--aicss-border));
}
.proposal-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.proposal-title-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.proposal-title {
  margin: 0;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  font-weight: 700;
  color: var(--aicss-text);
}
.proposal-body {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 8px;
}
.proposal-line {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
  line-height: 1.6;
}
.proposal-label {
  flex: 0 0 auto;
  color: var(--aicss-subtle);
}
.proposal-value {
  min-width: 0;
  color: var(--aicss-text-2);
  word-break: break-word;
}
.proposal-value.is-danger {
  color: var(--aicss-danger);
}
.proposal-code {
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--aicss-surface-2);
  font-family: var(--font-mono, Consolas, Menlo, monospace);
  font-size: 11px;
  color: var(--aicss-muted);
}
.proposal-actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 10px;
}

.empty-state {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 36px 0 28px;
}
.pager {
  display: flex;
  justify-content: flex-end;
  padding-top: 12px;
}

</style>
