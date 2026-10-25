<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { formatBytes } from '@/shared/utils/format-bytes'
import type { AdminStorageUsageSummary } from '@/shared/models/admin-storage'

const props = withDefaults(
  defineProps<{
    summary?: AdminStorageUsageSummary | null
    loading?: boolean
    failed?: boolean
  }>(),
  {
    summary: null,
    loading: false,
    failed: false,
  },
)

const emit = defineEmits<{ refresh: [] }>()
const { t } = useI18n()

const backendLabel = (backend: string) => {
  const key = `admin.storage.backendTypes.${backend}`
  const label = t(key)
  return label === key ? backend : label
}

const cloudRows = computed(() => {
  const cloud = props.summary?.cloud
  if (!cloud) return []
  return [
    {
      key: 'fileCenter',
      label: t('admin.storage.usage.cloudFileCenter'),
      bytes: cloud.file_center_bytes,
      count: cloud.file_center_count,
    },
    {
      key: 'knowledge',
      label: t('admin.storage.usage.cloudKnowledge'),
      bytes: cloud.knowledge_bytes,
      count: cloud.knowledge_count,
    },
    {
      key: 'other',
      label: t('admin.storage.usage.cloudOther'),
      bytes: cloud.other_bytes,
      count: cloud.other_count,
    },
  ]
})

const localRows = computed(() => {
  const local = props.summary?.local
  if (!local) return []
  return [
    {
      key: 'desktop',
      label: t('admin.storage.usage.desktopFiles'),
      bytes: local.desktop_bytes,
      count: local.desktop_count,
    },
    {
      key: 'serverLocal',
      label: t('admin.storage.usage.serverLocal'),
      bytes: local.server_local_bytes,
      count: local.server_local_count,
    },
  ]
})

const backendRows = computed(() =>
  Object.entries(props.summary?.by_backend || {})
    .map(([backend, item]) => ({
      backend,
      label: backendLabel(backend),
      count: Number(item.count || 0),
      size: Number(item.size || 0),
    }))
    .sort((a, b) => b.size - a.size),
)
</script>

<template>
  <AppCard
    variant="surface"
    padding="medium"
    class="admin-storage-usage"
    data-testid="admin-storage-usage-card"
  >
    <template #title>
      <div class="flex min-w-0 items-start justify-between gap-3">
        <div class="min-w-0">
          <div class="text-sm font-semibold text-text">{{ t('admin.storage.usage.title') }}</div>
          <div class="mt-0.5 text-[11px] leading-4 text-muted">
            {{ t('admin.storage.usage.hint') }}
          </div>
        </div>
        <AppButton
          variant="text"
          size="mini"
          :loading="loading"
          @click="emit('refresh')"
        >
          {{ t('admin.storage.usage.refresh') }}
        </AppButton>
      </div>
    </template>

    <div v-if="failed" class="text-xs text-muted">
      {{ t('admin.storage.usage.loadFailed') }}
    </div>

    <template v-else-if="summary">
      <div class="grid gap-3 sm:grid-cols-3">
        <div class="rounded-lg border border-border-c/60 bg-surface-2 px-3 py-2.5">
          <div class="text-[11px] text-muted">{{ t('admin.storage.usage.totalBytes') }}</div>
          <div class="mt-1 text-lg font-semibold text-text">
            {{ formatBytes(summary.total_bytes) }}
          </div>
          <div class="mt-0.5 text-[11px] text-muted">
            {{ t('admin.storage.usage.fileCount', { count: summary.total_files }) }}
          </div>
        </div>
        <div class="rounded-lg border border-border-c/60 bg-surface-2 px-3 py-2.5">
          <div class="text-[11px] text-muted">{{ t('admin.storage.usage.totalFiles') }}</div>
          <div class="mt-1 text-lg font-semibold text-text">{{ summary.total_files }}</div>
          <div class="mt-0.5 text-[11px] text-muted">
            {{ t('admin.storage.usage.accountsValue', { count: summary.account_count }) }}
          </div>
        </div>
        <div class="rounded-lg border border-border-c/60 bg-surface-2 px-3 py-2.5">
          <div class="text-[11px] text-muted">{{ t('admin.storage.usage.accounts') }}</div>
          <div class="mt-1 text-lg font-semibold text-text">{{ summary.account_count }}</div>
          <div class="mt-0.5 text-[11px] text-muted">
            {{ t('admin.storage.usage.desktopBytes', { size: formatBytes(summary.local.desktop_bytes) }) }}
          </div>
        </div>
      </div>

      <div class="grid gap-4 lg:grid-cols-2">
        <section class="flex flex-col gap-1.5">
          <h4 class="text-xs font-semibold text-text">{{ t('admin.storage.usage.cloudTitle') }}</h4>
          <div
            v-for="row in cloudRows"
            :key="row.key"
            class="flex items-center justify-between gap-3 text-xs"
          >
            <span class="text-muted">{{ row.label }}</span>
            <span class="text-text-2">
              {{ formatBytes(row.bytes) }} ·
              {{ t('admin.storage.usage.fileCount', { count: row.count }) }}
            </span>
          </div>
        </section>

        <section class="flex flex-col gap-1.5">
          <h4 class="text-xs font-semibold text-text">{{ t('admin.storage.usage.localTitle') }}</h4>
          <div
            v-for="row in localRows"
            :key="row.key"
            class="flex items-center justify-between gap-3 text-xs"
          >
            <span class="text-muted">{{ row.label }}</span>
            <span class="text-text-2">
              {{ formatBytes(row.bytes) }} ·
              {{ t('admin.storage.usage.fileCount', { count: row.count }) }}
            </span>
          </div>
        </section>
      </div>

      <section class="flex flex-col gap-2">
        <h4 class="text-xs font-semibold text-text">{{ t('admin.storage.usage.backendTitle') }}</h4>
        <div class="flex flex-wrap gap-1.5">
          <AppTag v-for="row in backendRows" :key="row.backend" variant="neutral" size="small">
            {{ row.label }} · {{ formatBytes(row.size) }} · {{ row.count }}
          </AppTag>
        </div>
      </section>

      <section class="flex flex-col gap-1.5">
        <h4 class="text-xs font-semibold text-text">{{ t('admin.storage.usage.topAccounts') }}</h4>
        <template v-if="(summary.top_accounts || []).length">
          <div
            v-for="account in summary.top_accounts || []"
            :key="account.account_id"
            class="flex items-center justify-between gap-3 text-xs"
          >
            <span class="truncate text-muted">
              {{ account.name || t('admin.storage.usage.unknownAccount') }}
            </span>
            <span class="shrink-0 text-text-2">
              {{ formatBytes(account.bytes) }} · {{ account.files }}
            </span>
          </div>
        </template>
        <p v-else class="text-[11px] text-muted">{{ t('admin.storage.usage.noAccounts') }}</p>
      </section>
    </template>

    <div v-else class="grid gap-3 sm:grid-cols-3">
      <div class="h-16 animate-pulse rounded-lg bg-surface-2" />
      <div class="h-16 animate-pulse rounded-lg bg-surface-2" />
      <div class="h-16 animate-pulse rounded-lg bg-surface-2" />
    </div>
  </AppCard>
</template>
