<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useAdminStore } from '@/shared/stores/admin'
import { listAdminRefunds, reviewRefund, type AdminRefundReviewAction } from '@/admin/services/admin-commerce'
import { type RefundRecord } from '@/shared/models/commerce'
import { getErrorMessage } from '@/shared/utils/error'
import AppPagination from '@/shared/components/AppPagination.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'

const { t } = useI18n()
const adminStore = useAdminStore()
const canManageRefund = computed(() => adminStore.hasPermission('refund:manage'))

const loading = ref(false)
const actionLoading = ref(false)
const refunds = ref<RefundRecord[]>([])
const total = ref(0)
const filters = ref({ status: '' as string, current_page: 1, page_size: 20 })

const reviewing = ref<{ record: RefundRecord; action: AdminRefundReviewAction } | null>(null)
const note = ref('')

const statusOptions = computed(() => [
  { label: t('admin.refunds.allStatus'), value: '' },
  { label: t('membership.status.refund.pending'), value: 'pending' },
  { label: t('membership.status.refund.approved'), value: 'approved' },
  { label: t('membership.status.refund.rejected'), value: 'rejected' },
  { label: t('membership.status.refund.manual_pending'), value: 'manual_pending' },
])

const modalTitle = computed(() => {
  if (!reviewing.value) return ''
  if (reviewing.value.action === 'approve') return t('admin.refunds.approveTitle')
  if (reviewing.value.action === 'manual-complete') return t('admin.refunds.manualCompleteTitle')
  return t('admin.refunds.rejectTitle')
})

const loadRefunds = async () => {
  loading.value = true
  try {
    const result = await listAdminRefunds(filters.value)
    refunds.value = result.list || []
    total.value = result.paginator?.total_record || 0
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.refunds.loadFailed')))
  } finally {
    loading.value = false
  }
}

const { page: listPage, pageSize: listPageSize } = paginationFromState(filters)
const { onPageChange, onPageSizeChange } = usePagination({
  page: listPage,
  pageSize: listPageSize,
  total,
  reload: loadRefunds,
})

const handleSearch = async () => {
  filters.value.current_page = 1
  await loadRefunds()
}

const openReview = (record: RefundRecord, action: AdminRefundReviewAction) => {
  reviewing.value = { record, action }
  note.value = ''
}

const closeReview = () => {
  reviewing.value = null
  note.value = ''
}

const submitReview = async () => {
  if (!reviewing.value) return
  actionLoading.value = true
  try {
    const result = await reviewRefund(reviewing.value.record.id, reviewing.value.action, note.value.trim())
    if (result.status === 'manual_pending') {
      Message.warning(t('admin.refunds.manualPending'))
    } else {
      Message.success(
        reviewing.value.action === 'approve'
          ? t('admin.refunds.approved')
          : reviewing.value.action === 'manual-complete'
            ? t('admin.refunds.manualCompleted')
            : t('admin.refunds.rejected'),
      )
    }
    closeReview()
    await loadRefunds()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.refunds.reviewFailed')))
  } finally {
    actionLoading.value = false
  }
}

const formatTime = (value: number | null) => {
  if (!value) return '-'
  return new Date(value * 1000).toLocaleString('zh-CN', { hour12: false })
}

const formatStatus = (status: string) => {
  return t(`membership.status.refund.${status}`) || status
}

const formatPayMethod = (method: string | undefined) => {
  return t(`membership.status.payMethod.${method || ''}`) || method || '-'
}

const formatPlanType = (planType: string) => {
  return t(`membership.status.planType.${planType}`) || planType
}

const copyUserId = async (id: string) => {
  try {
    await navigator.clipboard.writeText(id)
    Message.success(t('admin.refunds.idCopied'))
  } catch {
    Message.error(t('admin.refunds.copyFailed'))
  }
}

onMounted(loadRefunds)
</script>

<template>
  <section class="refunds-page">
    <header class="page-header">
      <div>
        <p class="page-kicker">Refunds</p>
        <h2>{{ t('admin.refunds.title') }}</h2>
        <p>{{ t('admin.refunds.description') }}</p>
      </div>
    </header>

    <section class="filter-panel">
      <a-select v-model="filters.status" :options="statusOptions" :placeholder="t('admin.refunds.statusPlaceholder')" />
      <a-button type="primary" :loading="loading" @click="handleSearch">{{ t('admin.refunds.search') }}</a-button>
    </section>

    <section class="panel">
      <AppTableScroll>
      <a-table :loading="loading" :data="refunds" :pagination="false" :scroll="{ x: 1700 }" :bordered="{ wrapper: true, cell: true }" row-key="id">
        <template #columns>
          <a-table-column :title="t('admin.refunds.user')" data-index="account_id">
            <template #cell="{ record }">
              <div class="cell-stack">
                <span>{{ record.user_name || record.user_email || '-' }}</span>
                <span v-if="record.user_email && record.user_name" class="cell-sub">{{ record.user_email }}</span>
                <div class="cell-id-row">
                  <code class="cell-id">{{ record.account_id }}</code>
                  <a-button v-if="record.account_id" size="mini" type="text" @click="copyUserId(record.account_id)">{{ t('admin.refunds.copyId') }}</a-button>
                </div>
              </div>
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.orderNo')" data-index="order_no" />
          <a-table-column :title="t('admin.refunds.planType')" data-index="plan_type">
            <template #cell="{ record }">
              {{ formatPlanType(record.plan_type) }}
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.payMethod')" data-index="pay_method">
            <template #cell="{ record }">
              {{ formatPayMethod(record.pay_method) }}
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.orderAmount')" data-index="order_amount">
            <template #cell="{ record }">
              ¥{{ Number(record.order_amount ?? record.amount ?? 0).toFixed(2) }}
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.consumedCredits')" data-index="consumed_credits">
            <template #cell="{ record }">
              {{ Number(record.consumed_credits || 0) }}
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.deductedAmount')" data-index="deducted_amount">
            <template #cell="{ record }">
              -¥{{ Number(record.deducted_amount || 0).toFixed(2) }}
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.refundAmount')" data-index="refund_amount">
            <template #cell="{ record }">
              ¥{{ Number(record.refund_amount ?? record.amount ?? 0).toFixed(2) }}
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.refundChannel')" data-index="refund_channel">
            <template #cell="{ record }">
              <div class="cell-stack">
                <span>{{ record.refund_channel || '-' }}</span>
                <span v-if="record.refund_no" class="cell-sub mono">{{ record.refund_no }}</span>
              </div>
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.channelStatus')" data-index="channel_status">
            <template #cell="{ record }">
              <div class="cell-stack">
                <span>{{ record.channel_status || '-' }}</span>
                <span v-if="record.channel_message" class="cell-sub">{{ record.channel_message }}</span>
              </div>
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.reason')" data-index="reason" />
          <a-table-column :title="t('admin.refunds.status')" data-index="status">
            <template #cell="{ record }">
              <a-tag>{{ formatStatus(record.status) }}</a-tag>
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.reviewNote')" data-index="review_note">
            <template #cell="{ record }">
              {{ record.review_note || '-' }}
            </template>
          </a-table-column>
          <a-table-column :title="t('admin.refunds.createdAt')" data-index="created_at">
            <template #cell="{ record }">
              {{ formatTime(record.created_at) }}
            </template>
          </a-table-column>
          <a-table-column v-if="canManageRefund" :title="t('admin.refunds.actions')" :width="220">
            <template #cell="{ record }">
              <a-space v-if="record.status === 'pending'">
                <a-button size="mini" type="primary" @click="openReview(record, 'approve')">{{ t('admin.refunds.approve') }}</a-button>
                <a-button size="mini" status="danger" @click="openReview(record, 'reject')">{{ t('admin.refunds.reject') }}</a-button>
              </a-space>
              <a-button
                v-else-if="record.status === 'manual_pending'"
                size="mini"
                type="primary"
                @click="openReview(record, 'manual-complete')"
              >
                {{ t('admin.refunds.manualComplete') }}
              </a-button>
            </template>
          </a-table-column>
        </template>
      </a-table>
      </AppTableScroll>
      <div class="pager">
        <AppPagination
          :total="total"
          :current="filters.current_page"
          :page-size="filters.page_size"
          @change="onPageChange"
          @page-size-change="onPageSizeChange"
        />
      </div>
    </section>

    <a-modal
      :visible="!!reviewing"
      :title="modalTitle"
      :ok-loading="actionLoading"
      :ok-text="t('common.actions.confirm')"
      @ok="submitReview"
      @cancel="closeReview"
    >
      <div class="review-form">
        <p v-if="reviewing" class="target-line">
          {{ reviewing.record.order_no }} · ¥{{ Number(reviewing.record.order_amount ?? reviewing.record.amount ?? 0).toFixed(2) }}
        </p>
        <div v-if="reviewing" class="refund-info-box">
          <div><span>{{ t('admin.refunds.payMethod') }}</span><strong>{{ formatPayMethod(reviewing.record.pay_method) }}</strong></div>
          <div><span>{{ t('admin.refunds.consumedCredits') }}</span><strong class="mono">{{ Number(reviewing.record.consumed_credits || 0) }}</strong></div>
          <div><span>{{ t('admin.refunds.deductedAmount') }}</span><strong class="mono">-¥{{ Number(reviewing.record.deducted_amount || 0).toFixed(2) }}</strong></div>
          <div><span>{{ t('admin.refunds.refundAmount') }}</span><strong class="mono">¥{{ Number(reviewing.record.refund_amount ?? reviewing.record.amount ?? 0).toFixed(2) }}</strong></div>
          <div v-if="reviewing.record.channel_message"><span>{{ t('admin.refunds.channelMessage') }}</span><strong>{{ reviewing.record.channel_message }}</strong></div>
        </div>
        <p v-if="reviewing?.action === 'approve'" class="hint">{{ t('admin.refunds.approveHint') }}</p>
        <p v-if="reviewing?.action === 'manual-complete'" class="hint">{{ t('admin.refunds.manualCompleteHint') }}</p>
        <a-textarea
          v-model="note"
          :placeholder="t('admin.refunds.notePlaceholder')"
          :max-length="1024"
          show-word-limit
        />
      </div>
    </a-modal>
  </section>
</template>

<style scoped>
.refunds-page {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 20px;
}

.page-header,
.panel,
.filter-panel {
  padding: 24px;
  border-radius: 22px;
  background: #fff;
  box-shadow: 0 14px 40px rgba(15, 23, 42, 0.06);
}

.page-header {
  background: linear-gradient(135deg, #101828, #36527e);
  color: #fff;
}

.page-kicker {
  margin: 0 0 8px;
  color: #a9c7ff;
  font-size: 12px;
  letter-spacing: 0.18em;
  text-transform: uppercase;
}

h2,
h3,
p {
  margin: 0;
}

.page-header p:not(.page-kicker) {
  margin-top: 8px;
  color: #d8e4f7;
}

.filter-panel {
  display: grid;
  grid-template-columns: 220px auto;
  gap: 12px;
  box-shadow: none;
  border: 1px solid #eef2f7;
}

.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 14px;
}

.review-form {
  display: grid;
  gap: 12px;
}

.cell-stack {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.cell-sub {
  color: #667085;
  font-size: 12px;
}

.cell-id-row {
  display: flex;
  align-items: center;
  gap: 4px;
}

.cell-id {
  font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace;
  font-size: 11px;
  color: #98a2b3;
}

.target-line {
  color: #101828;
  font-weight: 600;
}

.refund-info-box {
  display: grid;
  gap: 6px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid #eef2f7;
  font-size: 13px;
}

.refund-info-box > div {
  display: flex;
  justify-content: space-between;
  gap: 12px;
}

.refund-info-box span {
  color: #667085;
}

.hint {
  margin: 0;
  font-size: 12px;
  color: #b54708;
}

.mono {
  font-family: 'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace;
}
</style>