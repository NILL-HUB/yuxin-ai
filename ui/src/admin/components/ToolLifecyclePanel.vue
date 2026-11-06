<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import {
  getToolLifecycleConfig,
  listToolLifecycleRecords,
  triggerToolLifecycleSweep,
} from '@/admin/services/admin-tool-market'

interface LifecycleRecord {
  id: string
  action: string
  tool_id: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  created_at: number | null
}

const { t } = useI18n()
const loading = ref(false)
const sweeping = ref(false)
const items = ref<LifecycleRecord[]>([])
const config = ref<{
  tool_lifecycle: Record<string, unknown>
  tool_catalog: Record<string, unknown>
} | null>(null)

const filters = reactive({ action: '', tool_id: '' })
const paginator = ref({ current_page: 1, page_size: 20, total_record: 0 })
const { page, pageSize } = paginationFromState(paginator)

const actionOptions = computed(() => [
  'tool_lifecycle.retired',
  'tool_lifecycle.idle_warn',
  'tool_lifecycle.instance_disabled',
  'tool_lifecycle.instance_warn',
  'tool_lifecycle.low_success_rate',
  'tool_lifecycle.sweep_summary',
].map((value) => ({ value, label: t(`admin.toolMarket.lifecycle.actions.${value.split('.').pop()}`) })))

const load = async () => {
  loading.value = true
  try {
    const resp = await listToolLifecycleRecords({
      current_page: paginator.value.current_page,
      page_size: paginator.value.page_size,
      action: filters.action,
      tool_id: filters.tool_id,
    })
    items.value = (resp.data?.list || []) as LifecycleRecord[]
    paginator.value.total_record = resp.data?.paginator?.total_record || 0
    config.value = (await getToolLifecycleConfig()).data
  } catch {
    Message.error(t('admin.toolMarket.lifecycle.loadFailed'))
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

const runSweep = async (dryRun: boolean) => {
  sweeping.value = true
  try {
    const resp = await triggerToolLifecycleSweep(dryRun)
    const data = resp.data || {}
    Message.success(
      t('admin.toolMarket.lifecycle.sweepDone', {
        retired: data.usage_retired?.count ?? 0,
        warned: data.usage_warned?.count ?? 0,
        instances: data.instances_disabled?.count ?? 0,
        stale: data.catalog_stale?.count ?? 0,
      }),
    )
    await load()
  } catch {
    Message.error(t('admin.toolMarket.lifecycle.loadFailed'))
  } finally {
    sweeping.value = false
  }
}

const thresholds = computed(() => {
  const cfg = config.value?.tool_lifecycle || {}
  return [
    ['enabled', cfg.enabled],
    ['catalog_stale_days', cfg.catalog_stale_days],
    ['max_probe_failures', cfg.max_probe_failures],
    ['idle_warn_days', cfg.idle_warn_days],
    ['idle_retire_days', cfg.idle_retire_days],
    ['min_success_sample', cfg.min_success_sample],
    ['min_success_rate', cfg.min_success_rate],
    ['usage_warmup_days', cfg.usage_warmup_days],
  ] as Array<[string, unknown]>
})

const formatTime = (ts: number | null) => (ts ? new Date(ts * 1000).toLocaleString() : '—')

onMounted(load)
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex flex-wrap gap-2">
        <AppButton variant="secondary" :loading="sweeping" @click="runSweep(true)">
          {{ t('admin.toolMarket.lifecycle.dryRun') }}
        </AppButton>
        <AppButton variant="primary" :loading="sweeping" @click="runSweep(false)">
          {{ t('admin.toolMarket.lifecycle.runNow') }}
        </AppButton>
      </div>
      <router-link to="/admin/global-control-config" class="text-xs text-primary underline">
        {{ t('admin.toolMarket.lifecycle.editConfig') }}
      </router-link>
    </div>

    <AppCard variant="outline" padding="medium">
      <template #title>{{ t('admin.toolMarket.lifecycle.thresholds') }}</template>
      <div class="flex flex-wrap gap-2 text-xs">
        <AppTag v-for="[key, value] in thresholds" :key="key" variant="neutral">
          {{ t(`admin.toolMarket.lifecycle.fields.${key}`) }}: {{ String(value ?? '—') }}
        </AppTag>
      </div>
      <p class="mt-2 text-xs text-subtle">
        {{ t('admin.toolMarket.lifecycle.warmupHint', {
          days: config?.tool_lifecycle?.usage_warmup_days ?? 14,
        }) }}
      </p>
    </AppCard>

    <div class="flex flex-wrap items-center gap-2">
      <a-select
        v-model="filters.action"
        allow-clear
        :placeholder="t('admin.toolMarket.lifecycle.filterAction')"
        class="w-56"
        @change="load"
      >
        <a-option v-for="opt in actionOptions" :key="opt.value" :value="opt.value">
          {{ opt.label }}
        </a-option>
      </a-select>
      <a-input
        v-model="filters.tool_id"
        allow-clear
        :placeholder="t('admin.toolMarket.lifecycle.filterToolId')"
        class="w-64"
        @press-enter="load"
      />
      <AppButton variant="outline" @click="load">
        {{ t('admin.toolMarket.actions.refresh') }}
      </AppButton>
    </div>

    <a-spin :loading="loading" class="block">
      <AppEmpty v-if="!loading && !items.length" :title="t('admin.toolMarket.lifecycle.empty')" />
      <div v-else class="flex flex-col gap-2">
        <AppCard v-for="record in items" :key="record.id" variant="outline" padding="small">
          <div class="flex flex-wrap items-center gap-2 text-sm">
            <AppTag :variant="record.action.endsWith('retired') || record.action.endsWith('disabled') ? 'danger' : 'warning'">
              {{ t(`admin.toolMarket.lifecycle.actions.${record.action.split('.').pop()}`) }}
            </AppTag>
            <code v-if="record.tool_id" class="rounded bg-surface-2 px-1.5 py-0.5 text-xs text-subtle">
              {{ record.tool_id }}
            </code>
            <span class="text-xs text-subtle">{{ formatTime(record.created_at) }}</span>
          </div>
          <pre class="mt-1 overflow-x-auto text-xs text-muted">{{ JSON.stringify(record.after) }}</pre>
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
</template>
