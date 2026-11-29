<script setup lang="ts">
/**
 * 计费明细（模型计费 / 工具与 API）——原「计费中心」页的主体。
 *
 * 数据源唯一：`billing_usage_event`（应扣/实扣/成本/毛利 + 逐笔流水）。
 * 与「模型调用成本」互补：
 * - 本组件回答「谁付了钱、平台赚了多少」（财务对账）；
 * - 成本面板（routing_log）回答「钱花在哪个档位/入口/池子」（路由调优）。
 *
 * 2026-11-30：从「计费中心」独立页抽成可嵌入组件，与成本面板同页两个 tab，
 * 解决两个菜单指向同一件事、且原页面无设计基座（裸控件）的问题。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'

import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import {
  getBillingCenterAccounts,
  getBillingCenterEvents,
  getBillingCenterResources,
  getBillingCenterSummary,
} from '@/admin/services/admin-billing-center'
import { getErrorMessage } from '@/shared/utils/error'
import { formatNumber } from '@/admin/utils/cost-stats-format'
import { formatNaiveUtcIso } from '@/shared/utils/time-formatter'

const { t, locale } = useI18n()

type Bucket = {
  calls: number
  quantity: number
  sell_credits: number
  actual_credits: number
  cost_credits: number
  margin_credits: number
}
type Summary = { all: Bucket; model: Bucket; api: Bucket }
type ResourceRow = {
  resource_id: string
  resource_name: string
  resource_kind: string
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
  tool_name: string
  quantity: number
  unit: string
  estimated_credits: number
  actual_credits: number
  cost_credits: number
}

const group = ref<'model' | 'api'>('model')
const loading = ref(false)

const fmtDate = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const presetDays = ref<1 | 7 | 30>(7)
const start = ref(fmtDate(new Date(Date.now() - 6 * 86400000)))
const end = ref(fmtDate(new Date()))

const summary = ref<Summary | null>(null)
const resources = ref<ResourceRow[]>([])
const accounts = ref<AccountRow[]>([])
const events = ref<EventRow[]>([])
const eventPage = ref(1)
const eventPageSize = 20
const eventTotal = ref(0)

const EMPTY_BUCKET: Bucket = {
  calls: 0,
  quantity: 0,
  sell_credits: 0,
  actual_credits: 0,
  cost_credits: 0,
  margin_credits: 0,
}

const bucket = computed<Bucket>(() => {
  if (!summary.value) return EMPTY_BUCKET
  return group.value === 'model' ? summary.value.model : summary.value.api
})

const rangeParams = computed(() => ({
  ...(start.value ? { start: start.value } : {}),
  ...(end.value ? { end: end.value } : {}),
}))

/** 模型组没有「工具」概念，隐藏该列（此前固定展示导致整列为空） */
const showToolColumn = computed(() => group.value === 'api')

const num = (value: number | undefined) => formatNumber(Number(value ?? 0), locale.value)

const applyPreset = (days: 1 | 7 | 30) => {
  presetDays.value = days
  const now = new Date()
  end.value = fmtDate(now)
  start.value = fmtDate(new Date(now.getTime() - (days - 1) * 86400000))
  void loadAll()
}

const loadAll = async () => {
  loading.value = true
  try {
    const base = { ...rangeParams.value, group: group.value }
    const [s, r, a, e] = (await Promise.all([
      getBillingCenterSummary(rangeParams.value),
      getBillingCenterResources(base),
      getBillingCenterAccounts(base),
      getBillingCenterEvents({
        ...base,
        current_page: eventPage.value,
        page_size: eventPageSize,
      }),
    ])) as [
      { data?: Summary },
      { data?: { list?: ResourceRow[] } },
      { data?: { list?: AccountRow[] } },
      { data?: { list?: EventRow[]; paginator?: { total_record?: number } } },
    ]
    summary.value = s.data || null
    resources.value = r.data?.list || []
    accounts.value = a.data?.list || []
    events.value = e.data?.list || []
    eventTotal.value = e.data?.paginator?.total_record ?? 0
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.billingCenter.messages.loadFailed')))
  } finally {
    loading.value = false
  }
}

const onPageChange = (page: number) => {
  eventPage.value = page
  void loadAll()
}

watch(group, () => {
  eventPage.value = 1
  void loadAll()
})

onMounted(() => {
  void loadAll()
})
</script>

<template>
  <div class="bc-detail">
    <!-- 区间与分组 -->
    <AppCard variant="surface" padding="medium">
      <div class="bc-toolbar">
        <div class="bc-presets">
          <button
            v-for="opt in ([1, 7, 30] as const)"
            :key="opt"
            type="button"
            class="bc-preset"
            :class="{ 'is-on': presetDays === opt }"
            @click="applyPreset(opt)"
          >
            {{ t(`admin.billingCenter.presets.d${opt}`) }}
          </button>
          <div class="bc-range">
            <a-date-picker v-model="start" value-format="YYYY-MM-DD" size="small" />
            <span class="bc-range__sep">~</span>
            <a-date-picker v-model="end" value-format="YYYY-MM-DD" size="small" />
          </div>
        </div>
        <div class="bc-toolbar__right">
          <div class="bc-groups">
            <button
              v-for="key in (['model', 'api'] as const)"
              :key="key"
              type="button"
              class="bc-group"
              :class="{ 'is-on': group === key }"
              @click="group = key"
            >
              {{ t(`admin.billingCenter.groups.${key}`) }}
            </button>
          </div>
          <AppButton variant="secondary" size="small" :loading="loading" @click="loadAll">
            {{ t('admin.billingCenter.refresh') }}
          </AppButton>
        </div>
      </div>
    </AppCard>

    <!-- 总览卡片 -->
    <div class="bc-cards">
      <AppCard
        v-for="card in [
          { key: 'calls', value: num(bucket.calls), tone: 'neutral' },
          { key: 'sell', value: num(bucket.sell_credits), tone: 'neutral' },
          { key: 'cost', value: num(bucket.cost_credits), tone: 'neutral' },
          {
            key: 'margin',
            value: num(bucket.margin_credits),
            tone: bucket.margin_credits >= 0 ? 'success' : 'danger',
          },
        ]"
        :key="card.key"
        variant="surface"
        padding="medium"
      >
        <div class="bc-card__label">{{ t(`admin.billingCenter.cards.${card.key}`) }}</div>
        <div
          class="bc-card__value"
          :class="{ 'is-success': card.tone === 'success', 'is-danger': card.tone === 'danger' }"
        >
          {{ card.value }}
        </div>
      </AppCard>
    </div>

    <a-spin :loading="loading" class="bc-body">
      <!-- 按资源 -->
      <AppCard variant="surface" padding="medium">
        <h3 class="bc-section__title">{{ t('admin.billingCenter.sections.resources') }}</h3>
        <AppEmpty v-if="!resources.length" variant="inline" :title="t('admin.billingCenter.empty')" />
        <div v-else class="bc-table-wrap">
          <table class="bc-table">
            <thead>
              <tr>
                <th>{{ t('admin.billingCenter.columns.resource') }}</th>
                <th>{{ t('admin.billingCenter.columns.calls') }}</th>
                <th class="is-num">{{ t('admin.billingCenter.columns.quantity') }}</th>
                <th class="is-num">{{ t('admin.billingCenter.columns.sell') }}</th>
                <th class="is-num">{{ t('admin.billingCenter.columns.cost') }}</th>
                <th class="is-num">{{ t('admin.billingCenter.columns.margin') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in resources" :key="row.resource_id || row.resource_name">
                <td class="bc-cell__main">{{ row.resource_name }}</td>
                <td>{{ num(row.calls) }}</td>
                <td class="is-num">{{ num(row.quantity) }}</td>
                <td class="is-num">{{ num(row.sell_credits) }}</td>
                <td class="is-num">{{ num(row.cost_credits) }}</td>
                <td class="is-num" :class="row.margin_credits >= 0 ? 'is-success' : 'is-danger'">
                  {{ num(row.margin_credits) }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </AppCard>

      <!-- 按账号 -->
      <AppCard variant="surface" padding="medium">
        <h3 class="bc-section__title">{{ t('admin.billingCenter.sections.accounts') }}</h3>
        <AppEmpty v-if="!accounts.length" variant="inline" :title="t('admin.billingCenter.empty')" />
        <div v-else class="bc-table-wrap">
          <table class="bc-table">
            <thead>
              <tr>
                <th>{{ t('admin.billingCenter.columns.account') }}</th>
                <th>{{ t('admin.billingCenter.columns.calls') }}</th>
                <th class="is-num">{{ t('admin.billingCenter.columns.sell') }}</th>
                <th class="is-num">{{ t('admin.billingCenter.columns.actual') }}</th>
                <th class="is-num">{{ t('admin.billingCenter.columns.cost') }}</th>
                <th class="is-num">{{ t('admin.billingCenter.columns.margin') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in accounts" :key="row.account_id">
                <td>{{ row.account_name }}</td>
                <td>{{ num(row.calls) }}</td>
                <td class="is-num">{{ num(row.sell_credits) }}</td>
                <td class="is-num">{{ num(row.actual_credits) }}</td>
                <td class="is-num">{{ num(row.cost_credits) }}</td>
                <td class="is-num" :class="row.margin_credits >= 0 ? 'is-success' : 'is-danger'">
                  {{ num(row.margin_credits) }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </AppCard>

      <!-- 调用流水 -->
      <AppCard variant="surface" padding="medium">
        <h3 class="bc-section__title">{{ t('admin.billingCenter.sections.events') }}</h3>
        <AppEmpty v-if="!events.length" variant="inline" :title="t('admin.billingCenter.empty')" />
        <template v-else>
          <div class="bc-table-wrap">
            <table class="bc-table">
              <thead>
                <tr>
                  <th>{{ t('admin.billingCenter.columns.time') }}</th>
                  <th>{{ t('admin.billingCenter.columns.account') }}</th>
                  <th>{{ t('admin.billingCenter.columns.resource') }}</th>
                  <th v-if="showToolColumn">{{ t('admin.billingCenter.columns.tool') }}</th>
                  <th class="is-num">{{ t('admin.billingCenter.columns.sell') }}</th>
                  <th class="is-num">{{ t('admin.billingCenter.columns.actual') }}</th>
                  <th class="is-num">{{ t('admin.billingCenter.columns.cost') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in events" :key="row.id">
                  <td class="is-nowrap">{{ formatNaiveUtcIso(row.created_at) }}</td>
                  <td>{{ row.account_name || '—' }}</td>
                  <td>{{ row.resource_name || '—' }}</td>
                  <td v-if="showToolColumn">
                    <AppTag v-if="row.tool_name" variant="neutral" size="small">
                      {{ row.tool_name }}
                    </AppTag>
                    <span v-else class="bc-cell__muted">—</span>
                  </td>
                  <td class="is-num">{{ num(row.estimated_credits) }}</td>
                  <td class="is-num">{{ num(row.actual_credits) }}</td>
                  <td class="is-num">{{ num(row.cost_credits) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="bc-pager">
            <AppPagination
              :total="eventTotal"
              :current="eventPage"
              :page-size="eventPageSize"
              :show-page-size="false"
              align="end"
              @change="onPageChange"
            />
          </div>
        </template>
      </AppCard>
    </a-spin>
  </div>
</template>

<style scoped>
.bc-detail {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

/* 筛选栏 */
.bc-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.bc-toolbar__right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.bc-presets {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.bc-preset {
  padding: 5px 12px;
  border-radius: 8px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  color: var(--aicss-muted);
  font-size: 12px;
  line-height: 1.4;
  cursor: pointer;
  transition: all 0.15s ease;
}
.bc-preset:hover {
  border-color: var(--aicss-accent);
  color: var(--aicss-accent);
}
.bc-preset.is-on {
  background: var(--aicss-accent-soft);
  border-color: var(--aicss-accent);
  color: var(--aicss-accent);
  font-weight: 600;
}
.bc-range {
  display: flex;
  align-items: center;
  gap: 6px;
  padding-left: 4px;
}
.bc-range__sep {
  color: var(--aicss-muted);
  font-size: 12px;
}

/* 分组切换 */
.bc-groups {
  display: flex;
  gap: 6px;
  padding: 4px;
  border-radius: 10px;
  background: var(--aicss-surface-3);
  width: fit-content;
}
.bc-group {
  padding: 6px 14px;
  border-radius: 8px;
  border: none;
  background: transparent;
  color: var(--aicss-muted);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;
}
.bc-group.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-text);
  font-weight: 600;
  box-shadow: var(--aicss-shadow-sm, 0 1px 2px rgb(0 0 0 / 6%));
}

/* 总览卡片 */
.bc-cards {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}
@media (max-width: 900px) {
  .bc-cards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
.bc-card__label {
  font-size: 12px;
  color: var(--aicss-muted);
}
.bc-card__value {
  margin-top: 6px;
  font-size: 24px;
  font-weight: 600;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.bc-card__value.is-success {
  color: var(--aicss-success, #00b42a);
}
.bc-card__value.is-danger {
  color: var(--aicss-danger, #f53f3f);
}

/* 表格 */
.bc-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.bc-section__title {
  margin-bottom: 10px;
  font-size: 13px;
  font-weight: 600;
  color: var(--aicss-text);
}
.bc-table-wrap {
  overflow-x: auto;
}
.bc-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.bc-table th {
  padding: 8px 10px;
  text-align: left;
  font-weight: 500;
  color: var(--aicss-muted);
  background: var(--aicss-surface-3);
  white-space: nowrap;
}
.bc-table th:first-child {
  border-radius: 8px 0 0 8px;
}
.bc-table th:last-child {
  border-radius: 0 8px 8px 0;
}
.bc-table td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--aicss-border);
  color: var(--aicss-text);
}
.bc-table tbody tr:last-child td {
  border-bottom: none;
}
.bc-table .is-num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.bc-table .is-nowrap {
  white-space: nowrap;
}
.bc-table .is-success {
  color: var(--aicss-success, #00b42a);
}
.bc-table .is-danger {
  color: var(--aicss-danger, #f53f3f);
}
.bc-cell__main {
  font-weight: 500;
}
.bc-cell__muted {
  color: var(--aicss-muted);
}
.bc-pager {
  margin-top: 10px;
}
</style>
