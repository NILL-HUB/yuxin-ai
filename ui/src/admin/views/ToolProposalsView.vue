<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import {
  approveToolProposal,
  getToolProposalStats,
  listToolProposals,
  rejectToolProposal,
  rollbackToolProposal,
} from '@/admin/services/admin-tool-market'

interface AcquisitionCandidate {
  source?: string
  action?: string
  title?: string
  description?: string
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
  recommended_action: string
  selected_candidate: AcquisitionCandidate
  candidates: AcquisitionCandidate[]
  evidence: Record<string, unknown>
  observation_until: number | null
  observation_result: string
  installed_provider_id: string
  created_at: number | null
}

const { t } = useI18n()
const loading = ref(false)
const acting = ref('')
const items = ref<ToolProposal[]>([])
const stats = ref<{ status_distribution: Record<string, number>; tier_distribution: Record<string, number> } | null>(null)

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
  } catch {
    Message.error(t('admin.toolMarket.proposal.loadFailed'))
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

const act = async (item: ToolProposal, action: 'approve' | 'reject' | 'rollback') => {
  acting.value = `${action}:${item.id}`
  try {
    if (action === 'approve') {
      await approveToolProposal(item.id)
      Message.success(t('admin.toolMarket.proposal.approveSuccess'))
    } else if (action === 'reject') {
      await rejectToolProposal(item.id, 'admin rejected')
      Message.success(t('admin.toolMarket.proposal.rejectSuccess'))
    } else {
      await rollbackToolProposal(item.id, 'admin rollback')
      Message.success(t('admin.toolMarket.proposal.rollbackSuccess'))
    }
    await load()
  } catch {
    Message.error(t('admin.toolMarket.proposal.loadFailed'))
  } finally {
    acting.value = ''
  }
}

const tierVariant = (tier: string) => {
  if (tier === 'A') return 'success'
  if (tier === 'B') return 'info'
  if (tier === 'C') return 'warning'
  return 'danger'
}

const statusVariant = (status: string) => {
  if (status === 'applied' || status === 'approved') return 'success'
  if (status === 'rejected' || status === 'rolled_back' || status === 'denied_duplicate') return 'danger'
  if (status === 'pending') return 'warning'
  return 'neutral'
}

const observationText = (item: ToolProposal) => {
  if (!item.observation_until) return t('admin.toolMarket.proposal.observationNone')
  return t('admin.toolMarket.proposal.observationUntil', {
    time: new Date(item.observation_until * 1000).toLocaleString(),
  })
}

const canApprove = (item: ToolProposal) =>
  item.status === 'pending' || item.status === 'auto_approved'
const canRollback = (item: ToolProposal) =>
  item.status === 'applied' && !item.observation_result

onMounted(load)
</script>

<template>
  <AppPageScroll>
    <div class="flex flex-col gap-4 p-4">
      <header class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 class="text-lg font-semibold text-text">{{ t('admin.toolMarket.proposal.title') }}</h1>
          <p class="mt-1 text-sm text-muted">{{ t('admin.toolMarket.proposal.subtitle') }}</p>
        </div>
        <div class="flex flex-wrap gap-2 text-xs text-subtle">
          <AppTag variant="warning">
            {{ t('admin.toolMarket.proposal.stats.pending') }}:
            {{ stats?.status_distribution?.pending ?? 0 }}
          </AppTag>
          <AppTag variant="info">
            {{ t('admin.toolMarket.proposal.stats.autoApproved') }}:
            {{ stats?.status_distribution?.auto_approved ?? 0 }}
          </AppTag>
          <AppTag variant="success">
            {{ t('admin.toolMarket.proposal.stats.applied') }}:
            {{ stats?.status_distribution?.applied ?? 0 }}
          </AppTag>
          <AppTag variant="danger">
            {{ t('admin.toolMarket.proposal.stats.rolledBack') }}:
            {{ stats?.status_distribution?.rolled_back ?? 0 }}
          </AppTag>
        </div>
      </header>

      <div class="flex flex-wrap items-center gap-2">
        <a-input
          v-model="filters.keyword"
          allow-clear
          :placeholder="t('admin.toolMarket.proposal.filters.keyword')"
          class="w-64"
          @press-enter="load"
        />
        <a-select
          v-model="filters.status"
          allow-clear
          :placeholder="t('admin.toolMarket.proposal.filters.statusAll')"
          class="w-40"
          @change="load"
        >
          <a-option v-for="opt in statusOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
        <a-select
          v-model="filters.tier"
          allow-clear
          :placeholder="t('admin.toolMarket.proposal.filters.tierAll')"
          class="w-44"
          @change="load"
        >
          <a-option v-for="opt in tierOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
        <AppButton variant="outline" @click="load">
          {{ t('admin.toolMarket.actions.refresh') }}
        </AppButton>
      </div>

      <a-spin :loading="loading" class="block">
        <AppEmpty v-if="!loading && !items.length" :title="t('admin.toolMarket.proposal.empty')" />
        <div v-else class="flex flex-col gap-3">
          <AppCard v-for="item in items" :key="item.id" variant="outline" padding="medium">
            <template #title>
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-medium text-text">{{ item.gap_descriptor || item.gap_key }}</span>
                <AppTag :variant="tierVariant(item.approval_tier)">
                  {{ t(`admin.toolMarket.proposal.tier.${item.approval_tier}`) }}
                </AppTag>
                <AppTag :variant="statusVariant(item.status)">
                  {{ t(`admin.toolMarket.proposal.status.${item.status}`) }}
                </AppTag>
                <AppTag variant="neutral">{{ item.risk_level }}</AppTag>
              </div>
            </template>

            <div class="flex flex-col gap-2 text-sm">
              <div v-if="item.decision_reason" class="text-muted">
                <span class="text-subtle">{{ t('admin.toolMarket.proposal.decisionReason') }}：</span>
                {{ item.decision_reason }}
              </div>
              <div v-if="item.selected_candidate?.title" class="text-text">
                {{ item.selected_candidate.title }}
                <span v-if="item.selected_candidate.external_id" class="ml-2 text-xs text-subtle">
                  {{ item.selected_candidate.external_id }}
                </span>
              </div>
              <div class="text-xs text-subtle">{{ observationText(item) }}</div>
            </div>

            <div class="mt-3 flex flex-wrap gap-2">
              <AppButton
                v-if="canApprove(item)"
                variant="primary"
                size="small"
                :loading="acting === `approve:${item.id}`"
                @click="act(item, 'approve')"
              >
                {{ t('admin.toolMarket.proposal.actions.approve') }}
              </AppButton>
              <AppButton
                v-if="canApprove(item)"
                variant="danger"
                size="small"
                :loading="acting === `reject:${item.id}`"
                @click="act(item, 'reject')"
              >
                {{ t('admin.toolMarket.proposal.actions.reject') }}
              </AppButton>
              <AppButton
                v-if="canRollback(item)"
                variant="secondary"
                size="small"
                :loading="acting === `rollback:${item.id}`"
                @click="act(item, 'rollback')"
              >
                {{ t('admin.toolMarket.proposal.actions.rollback') }}
              </AppButton>
            </div>
          </AppCard>
        </div>
      </a-spin>

      <AppPagination
        :total="paginator.total_record"
        :current="paginator.current_page"
        :page-size="paginator.page_size"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
    </div>
  </AppPageScroll>
</template>
