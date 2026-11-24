<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import {
  getBillingCenterAccounts,
  getBillingCenterEvents,
  getBillingCenterResources,
  getBillingCenterSummary,
} from '@/admin/services/admin-billing-center'
import { getErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()

type Bucket = { calls: number; quantity: number; sell_credits: number; actual_credits: number; cost_credits: number; margin_credits: number }
type Summary = { all: Bucket; model: Bucket; api: Bucket }
type ResourceRow = { resource_id: string; resource_name: string; resource_kind: string; calls: number; quantity: number; sell_credits: number; actual_credits: number; cost_credits: number; margin_credits: number }
type AccountRow = { account_id: string; account_name: string; calls: number; sell_credits: number; actual_credits: number; cost_credits: number; margin_credits: number }
type EventRow = { id: string; created_at: string; account_name: string; resource_name: string; tool_name: string; quantity: number; unit: string; estimated_credits: number; actual_credits: number; cost_credits: number }

const group = ref<'model' | 'api'>('model')
const loading = ref(false)
const fmtDate = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
// 默认最近 7 天：此前 start/end 初始为空且不传范围，后端按极窄窗口统计 → 首屏
// 恒为「暂无数据」，而同一批数据在成本面板（默认 7 天）有数百条（2026-11-24 实测 I-006）。
const start = ref(fmtDate(new Date(new Date().getTime() - 6 * 86400000)))
const end = ref(fmtDate(new Date()))
const summary = ref<Summary | null>(null)
const resources = ref<ResourceRow[]>([])
const accounts = ref<AccountRow[]>([])
const events = ref<EventRow[]>([])
const eventPage = ref(1)
const eventPageSize = 20
const eventTotal = ref(0)

const bucket = computed<Bucket>(() => {
  if (!summary.value) return { calls: 0, quantity: 0, sell_credits: 0, actual_credits: 0, cost_credits: 0, margin_credits: 0 }
  return group.value === 'model' ? summary.value.model : summary.value.api
})

const rangeParams = computed(() => ({ ...(start.value ? { start: start.value } : {}), ...(end.value ? { end: end.value } : {}) }))

const setPreset = (days: number | 'today') => {
  const now = new Date()
  const from = new Date(now)
  if (days !== 'today') from.setDate(from.getDate() - days + 1)
  start.value = fmtDate(from)
  end.value = fmtDate(now)
  loadAll()
}

const loadAll = async () => {
  loading.value = true
  try {
    const base = { ...rangeParams.value, group: group.value }
    const [s, r, a, e] = (await Promise.all([
      getBillingCenterSummary(rangeParams.value),
      getBillingCenterResources(base),
      getBillingCenterAccounts(base),
      getBillingCenterEvents({ ...base, current_page: eventPage.value, page_size: eventPageSize }),
    ])) as [
      { data?: Summary }, { data?: { list?: ResourceRow[] } },
      { data?: { list?: AccountRow[] } }, { data?: { list?: EventRow[]; paginator?: { total_record?: number } } },
    ]
    summary.value = s.data || null
    resources.value = r.data?.list || []
    accounts.value = a.data?.list || []
    events.value = e.data?.list || []
    eventTotal.value = e.data?.paginator?.total_record || 0
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.billingCenter.messages.loadFailed')))
  } finally {
    loading.value = false
  }
}

watch(group, () => { eventPage.value = 1; loadAll() })
const onEventPageChange = (page: number) => { eventPage.value = page; loadAll() }
onMounted(() => setPreset('today'))
</script>

<template>
  <div class="p-4">
    <div class="mb-4 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 class="text-xl font-semibold">{{ t('admin.billingCenter.title') }}</h1>
        <p class="mt-1 text-sm text-gray-500">{{ t('admin.billingCenter.subtitle') }}</p>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <a-button size="small" @click="setPreset('today')">{{ t('admin.billingCenter.presets.today') }}</a-button>
        <a-button size="small" @click="setPreset(7)">{{ t('admin.billingCenter.presets.week') }}</a-button>
        <a-button size="small" @click="setPreset(30)">{{ t('admin.billingCenter.presets.month') }}</a-button>
        <a-date-picker v-model="start" value-format="YYYY-MM-DD" size="small" />
        <span class="text-gray-400">~</span>
        <a-date-picker v-model="end" value-format="YYYY-MM-DD" size="small" />
        <a-button size="small" type="primary" :loading="loading" @click="loadAll">{{ t('admin.billingCenter.refresh') }}</a-button>
      </div>
    </div>

    <a-tabs v-model:active-key="group" type="rounded">
      <a-tab-pane key="model" :title="t('admin.billingCenter.groups.model')" />
      <a-tab-pane key="api" :title="t('admin.billingCenter.groups.api')" />
    </a-tabs>

    <div class="mb-4 mt-3 grid grid-cols-2 gap-3 lg:grid-cols-4">
      <div class="rounded-lg border bg-white p-4"><div class="text-xs text-gray-500">{{ t('admin.billingCenter.cards.calls') }}</div><div class="mt-1 text-2xl font-semibold">{{ bucket.calls }}</div></div>
      <div class="rounded-lg border bg-white p-4"><div class="text-xs text-gray-500">{{ t('admin.billingCenter.cards.sell') }}</div><div class="mt-1 text-2xl font-semibold">{{ bucket.sell_credits }}</div></div>
      <div class="rounded-lg border bg-white p-4"><div class="text-xs text-gray-500">{{ t('admin.billingCenter.cards.cost') }}</div><div class="mt-1 text-2xl font-semibold">{{ bucket.cost_credits }}</div></div>
      <div class="rounded-lg border bg-white p-4"><div class="text-xs text-gray-500">{{ t('admin.billingCenter.cards.margin') }}</div><div class="mt-1 text-2xl font-semibold" :class="bucket.margin_credits >= 0 ? 'text-green-600' : 'text-red-600'">{{ bucket.margin_credits }}</div></div>
    </div>

    <a-spin :loading="loading" class="block">
      <div class="mb-4 rounded-lg border bg-white p-4">
        <h2 class="mb-3 text-sm font-semibold">{{ t('admin.billingCenter.sections.resources') }}</h2>
        <a-table :data="resources" :pagination="false" size="small" row-key="resource_id">
          <template #columns>
            <a-table-column :title="t('admin.billingCenter.columns.resource')" data-index="resource_name" />
            <a-table-column :title="t('admin.billingCenter.columns.kind')" data-index="resource_kind" />
            <a-table-column :title="t('admin.billingCenter.columns.calls')" data-index="calls" />
            <a-table-column :title="t('admin.billingCenter.columns.quantity')" data-index="quantity" />
            <a-table-column :title="t('admin.billingCenter.columns.sell')" data-index="sell_credits" />
            <a-table-column :title="t('admin.billingCenter.columns.cost')" data-index="cost_credits" />
            <a-table-column :title="t('admin.billingCenter.columns.margin')" data-index="margin_credits" />
          </template>
        </a-table>
      </div>

      <div class="mb-4 rounded-lg border bg-white p-4">
        <h2 class="mb-3 text-sm font-semibold">{{ t('admin.billingCenter.sections.accounts') }}</h2>
        <a-table :data="accounts" :pagination="false" size="small" row-key="account_id">
          <template #columns>
            <a-table-column :title="t('admin.billingCenter.columns.account')" data-index="account_name" />
            <a-table-column :title="t('admin.billingCenter.columns.calls')" data-index="calls" />
            <a-table-column :title="t('admin.billingCenter.columns.sell')" data-index="sell_credits" />
            <a-table-column :title="t('admin.billingCenter.columns.actual')" data-index="actual_credits" />
            <a-table-column :title="t('admin.billingCenter.columns.cost')" data-index="cost_credits" />
            <a-table-column :title="t('admin.billingCenter.columns.margin')" data-index="margin_credits" />
          </template>
        </a-table>
      </div>

      <div class="rounded-lg border bg-white p-4">
        <h2 class="mb-3 text-sm font-semibold">{{ t('admin.billingCenter.sections.events') }}</h2>
        <a-table :data="events" :pagination="{ current: eventPage, pageSize: eventPageSize, total: eventTotal, showTotal: true, showPageSize: false }" size="small" row-key="id" @page-change="onEventPageChange">
          <template #columns>
            <a-table-column :title="t('admin.billingCenter.columns.time')" data-index="created_at" />
            <a-table-column :title="t('admin.billingCenter.columns.account')" data-index="account_name" />
            <a-table-column :title="t('admin.billingCenter.columns.resource')" data-index="resource_name" />
            <a-table-column :title="t('admin.billingCenter.columns.tool')" data-index="tool_name" />
            <a-table-column :title="t('admin.billingCenter.columns.quantity')"><template #cell="{ record }">{{ record.quantity }} {{ record.unit }}</template></a-table-column>
            <a-table-column :title="t('admin.billingCenter.columns.sell')" data-index="estimated_credits" />
            <a-table-column :title="t('admin.billingCenter.columns.actual')" data-index="actual_credits" />
            <a-table-column :title="t('admin.billingCenter.columns.cost')" data-index="cost_credits" />
          </template>
        </a-table>
      </div>
    </a-spin>
  </div>
</template>
