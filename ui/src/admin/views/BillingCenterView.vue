<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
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

type SummaryBucket = {
  resource_kind_count?: number
  calls: number
  quantity: number
  sell_credits: number
  actual_credits: number
  cost_credits: number
  margin_credits: number
}
type Summary = { all: SummaryBucket; model: SummaryBucket; api: SummaryBucket }
type ResourceRow = {
  resource_id: string
  resource_name: string
  resource_kind: string
  billing_group: 'model' | 'api'
  calls: number
  quantity: number
  sell_credits: number
  actual_credits: number
  cost_credits: number
  margin_credits: number
}
type AccountRow = {
  account_id: string
  account_name: string
  calls: number
  sell_credits: number
  actual_credits: number
  cost_credits: number
  margin_credits: number
}
type EventRow = {
  id: string
  created_at: string
  account_name: string
  resource_name: string
  resource_kind: string
  billing_group: string
  tool_name: string
  source_type: string
  quantity: number
  unit: string
  estimated_credits: number
  actual_credits: number
  cost_credits: number
}

const loading = ref(false)
const group = ref<'' | 'model' | 'api'>('')
const start = ref('')
const end = ref('')
const summary = ref<Summary | null>(null)
const resources = ref<ResourceRow[]>([])
const accounts = ref<AccountRow[]>([])
const events = ref<EventRow[]>([])
const eventPage = ref(1)
const eventPageSize = 20
const eventTotal = ref(0)

const summaryCards = computed(() => {
  const bucket =
    group.value === 'model'
      ? summary.value?.model
      : group.value === 'api'
        ? summary.value?.api
        : summary.value?.all
  return {
    calls: bucket?.calls || 0,
    sell: bucket?.sell_credits || 0,
    cost: bucket?.cost_credits || 0,
    margin: bucket?.margin_credits || 0,
  }
})

const rangeParams = computed(() => ({
  ...(start.value ? { start: start.value } : {}),
  ...(end.value ? { end: end.value } : {}),
}))

const setPreset = (days: number | 'today') => {
  const now = new Date()
  const format = (date: Date) =>
    `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
  const from = new Date(now)
  if (days === 'today') {
    start.value = format(now)
  } else {
    from.setDate(from.getDate() - days + 1)
    start.value = format(from)
  }
  end.value = format(now)
  loadAll()
}

const loadAll = async () => {
  loading.value = true
  try {
    const base = { ...rangeParams.value, group: group.value }
    const [summaryResult, resourceResult, accountResult, eventResult] = (await Promise.all([
      getBillingCenterSummary(rangeParams.value),
      getBillingCenterResources(base),
      getBillingCenterAccounts(base),
      getBillingCenterEvents({ ...base, current_page: eventPage.value, page_size: eventPageSize }),
    ])) as [
      { data?: Summary },
      { data?: { list?: ResourceRow[] } },
      { data?: { list?: AccountRow[] } },
      { data?: { list?: EventRow[]; paginator?: { total_record?: number } } },
    ]
    summary.value = summaryResult.data || null
    resources.value = resourceResult.data?.list || []
    accounts.value = accountResult.data?.list || []
    events.value = eventResult.data?.list || []
    eventTotal.value = eventResult.data?.paginator?.total_record || 0
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.billingCenter.messages.loadFailed')))
  } finally {
    loading.value = false
  }
}

const onEventPageChange = (page: number) => {
  eventPage.value = page
  loadAll()
}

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
        <a-date-picker v-model="start" value-format="YYYY-MM-DD" size="small" :placeholder="t('admin.billingCenter.start')" />
        <span class="text-gray-400">~</span>
        <a-date-picker v-model="end" value-format="YYYY-MM-DD" size="small" :placeholder="t('admin.billingCenter.end')" />
        <a-button size="small" type="primary" :loading="loading" @click="loadAll">
          {{ t('admin.billingCenter.refresh') }}
        </a-button>
      </div>
    </div>

    <div class="mb-4 flex items-center gap-2">
      <a-radio-group v-model="group" type="button" size="small" @change="loadAll">
        <a-radio value="">{{ t('admin.billingCenter.groups.all') }}</a-radio>
        <a-radio value="model">{{ t('admin.billingCenter.groups.model') }}</a-radio>
        <a-radio value="api">{{ t('admin.billingCenter.groups.api') }}</a-radio>
      </a-radio-group>
    </div>

    <div class="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
      <div class="rounded-lg border bg-white p-4">
        <div class="text-xs text-gray-500">{{ t('admin.billingCenter.cards.calls') }}</div>
        <div class="mt-1 text-2xl font-semibold">{{ summaryCards.calls }}</div>
      </div>
      <div class="rounded-lg border bg-white p-4">
        <div class="text-xs text-gray-500">{{ t('admin.billingCenter.cards.sell') }}</div>
        <div class="mt-1 text-2xl font-semibold">{{ summaryCards.sell }}</div>
      </div>
      <div class="rounded-lg border bg-white p-4">
        <div class="text-xs text-gray-500">{{ t('admin.billingCenter.cards.cost') }}</div>
        <div class="mt-1 text-2xl font-semibold">{{ summaryCards.cost }}</div>
      </div>
      <div class="rounded-lg border bg-white p-4">
        <div class="text-xs text-gray-500">{{ t('admin.billingCenter.cards.margin') }}</div>
        <div class="mt-1 text-2xl font-semibold" :class="summaryCards.margin >= 0 ? 'text-green-600' : 'text-red-600'">
          {{ summaryCards.margin }}
        </div>
      </div>
    </div>

    <a-spin :loading="loading" class="block">
      <div class="mb-4 rounded-lg border bg-white p-4">
        <h2 class="mb-3 text-sm font-semibold">{{ t('admin.billingCenter.sections.resources') }}</h2>
        <a-table :data="resources" :pagination="false" size="small" row-key="resource_id">
          <template #columns>
            <a-table-column :title="t('admin.billingCenter.columns.resource')" data-index="resource_name" />
            <a-table-column :title="t('admin.billingCenter.columns.kind')" data-index="resource_kind" />
            <a-table-column :title="t('admin.billingCenter.columns.group')">
              <template #cell="{ record }">
                <a-tag :color="record.billing_group === 'model' ? 'arcoblue' : 'orange'" size="small">
                  {{ record.billing_group === 'model' ? t('admin.billingCenter.groups.model') : t('admin.billingCenter.groups.api') }}
                </a-tag>
              </template>
            </a-table-column>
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
        <a-table
          :data="events"
          :pagination="{
            current: eventPage,
            pageSize: eventPageSize,
            total: eventTotal,
            showTotal: true,
            showPageSize: false,
          }"
          size="small"
          row-key="id"
          @page-change="onEventPageChange"
        >
          <template #columns>
            <a-table-column :title="t('admin.billingCenter.columns.time')" data-index="created_at" />
            <a-table-column :title="t('admin.billingCenter.columns.account')" data-index="account_name" />
            <a-table-column :title="t('admin.billingCenter.columns.resource')" data-index="resource_name" />
            <a-table-column :title="t('admin.billingCenter.columns.tool')" data-index="tool_name" />
            <a-table-column :title="t('admin.billingCenter.columns.quantity')">
              <template #cell="{ record }">{{ record.quantity }} {{ record.unit }}</template>
            </a-table-column>
            <a-table-column :title="t('admin.billingCenter.columns.sell')" data-index="estimated_credits" />
            <a-table-column :title="t('admin.billingCenter.columns.actual')" data-index="actual_credits" />
            <a-table-column :title="t('admin.billingCenter.columns.cost')" data-index="cost_credits" />
          </template>
        </a-table>
      </div>
    </a-spin>
  </div>
</template>
