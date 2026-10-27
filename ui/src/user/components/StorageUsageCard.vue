<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { useI18n } from 'vue-i18n'

import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppTag from '@/shared/components/AppTag.vue'
import KnowledgeStorageBreakdownModal from '@/user/components/storage-usage/KnowledgeStorageBreakdownModal.vue'
import { formatBytes } from '@/shared/utils/format-bytes'
import type { StorageUsage } from '@/shared/models/storage-usage'

type LocalFileCenterUsage = {
  bytes: number
  count: number
  available?: boolean
}

const props = withDefaults(
  defineProps<{
    usage?: StorageUsage | null
    /** 本机文件目录统计由桌面端 bridge 汇总后传入；Web 不传 */
    localFileCenter?: LocalFileCenterUsage | null
    loading?: boolean
    failed?: boolean
    variant?: 'panel' | 'inline'
    showRefresh?: boolean
    showUpgrade?: boolean
  }>(),
  {
    usage: null,
    localFileCenter: null,
    loading: false,
    failed: false,
    variant: 'panel',
  },
)

const emit = defineEmits<{
  refresh: []
  upgrade: []
}>()

const { t } = useI18n()

defineOptions({ inheritAttrs: false })

const isPanel = computed(() => props.variant === 'panel')
const shouldShowRefresh = computed(() => props.showRefresh ?? isPanel.value)
const shouldShowUpgrade = computed(() => props.showUpgrade ?? isPanel.value)
const percent = computed(() => {
  const raw = Number(props.usage?.usage_percent ?? 0)
  return Number.isFinite(raw) ? Math.max(0, raw) : 0
})
const barPercent = computed(() => Math.min(percent.value, 100))
const status = computed<'normal' | 'warning' | 'danger'>(() => {
  if (percent.value >= 100) return 'danger'
  if (percent.value >= 90) return 'warning'
  return 'normal'
})
const statusLabel = computed(() => {
  if (status.value === 'danger') return t('storageUsage.full')
  if (status.value === 'warning') return t('storageUsage.nearFull')
  return ''
})
const usedOfTotal = computed(() =>
  t('storageUsage.usedOfTotal', {
    used: formatBytes(props.usage?.used_bytes ?? 0),
    total: formatBytes(props.usage?.total_bytes ?? 0),
  }),
)
const unaccounted = computed(() => Number(props.usage?.cloud?.unaccounted_bytes || 0))
const localAvailable = computed(
  () => Boolean(props.usage?.local?.available) || Boolean(props.localFileCenter?.available),
)
const localFileBytes = computed(() => Number(props.localFileCenter?.bytes || 0))
const localFileCount = computed(() => Number(props.localFileCenter?.count || 0))
const localKnowledgeBytes = computed(() => Number(props.usage?.local?.knowledge_bytes || 0))
const localKnowledgeCount = computed(() => Number(props.usage?.local?.knowledge_count || 0))
const showKnowledgeBreakdown = ref(false)

const breakdownRows = computed(() => {
  const cloud = props.usage?.cloud
  if (!cloud) return []
  return [
    {
      key: 'fileCenter',
      label: t('storageUsage.breakdown.fileCenter'),
      bytes: cloud.file_center_bytes,
      count: cloud.file_center_count,
      countType: 'files' as const,
    },
    {
      key: 'knowledge',
      label: t('storageUsage.breakdown.knowledge'),
      bytes: cloud.knowledge_bytes,
      count: cloud.knowledge_count,
      countType: 'documents' as const,
    },
    {
      key: 'recycle',
      label: t('storageUsage.breakdown.recycle'),
      bytes: cloud.recycle_bytes,
      count: null,
      countType: 'files' as const,
    },
    {
      key: 'other',
      label: t('storageUsage.breakdown.other'),
      bytes: cloud.other_bytes,
      count: null,
      countType: 'files' as const,
    },
  ]
})

const countLabel = (count: number, type: 'files' | 'documents') => {
  if (type === 'documents') return t('storageUsage.countDocuments', { count })
  return t('storageUsage.countFiles', { count })
}
</script>

<template>
  <AppCard
    v-if="isPanel"
    variant="surface"
    padding="medium"
    v-bind="$attrs"
    class="storage-usage-card"
    data-testid="storage-usage-card"
    data-variant="panel"
  >
    <template #title>
      <div class="flex min-w-0 items-center justify-between gap-2">
        <div class="flex min-w-0 items-center gap-2">
          <span class="truncate text-sm font-semibold text-text">
            {{ t('storageUsage.title') }}
          </span>
          <AppTag
            v-if="status !== 'normal'"
            :variant="status === 'danger' ? 'danger' : 'warning'"
            size="small"
          >
            {{ statusLabel }}
          </AppTag>
        </div>
        <AppButton
          v-if="shouldShowRefresh"
          variant="text"
          size="mini"
          :loading="loading"
          @click="emit('refresh')"
        >
          {{ t('storageUsage.refresh') }}
        </AppButton>
      </div>
    </template>

    <div v-if="failed" class="text-xs text-muted">
      {{ t('storageUsage.loadFailed') }}
    </div>

    <template v-else-if="usage">
      <div class="flex items-end justify-between gap-2">
        <span class="text-sm font-medium text-text">{{ usedOfTotal }}</span>
        <span class="text-xs font-semibold text-text-2">{{ percent.toFixed(1) }}%</span>
      </div>

      <div class="storage-usage-card__bar" aria-hidden="true">
        <div
          class="storage-usage-card__fill"
          :class="{ 'is-warning': status === 'warning', 'is-danger': status === 'danger' }"
          :style="{ width: `${barPercent}%` }"
        />
      </div>

      <div v-if="breakdownRows.length" class="flex flex-col gap-1.5">
        <span class="text-[11px] font-semibold text-muted">{{ t('storageUsage.breakdownTitle') }}</span>
        <div
          v-for="row in breakdownRows"
          :key="row.key"
          class="flex items-center justify-between gap-3 text-xs"
        >
          <button
            v-if="row.key === 'knowledge'"
            type="button"
            class="storage-usage-card__link"
            @click="showKnowledgeBreakdown = true"
          >
            {{ row.label }}
            <span class="storage-usage-card__chevron">›</span>
          </button>
          <RouterLink
            v-else-if="row.key === 'recycle'"
            to="/recycle-bin"
            class="storage-usage-card__link"
          >
            {{ row.label }}
            <span class="storage-usage-card__hint">{{ t('storageUsage.cleanRecycle') }}</span>
          </RouterLink>
          <span v-else class="text-muted">{{ row.label }}</span>
          <span class="text-text-2">
            {{ formatBytes(row.bytes) }}
            <template v-if="row.count !== null">
              · {{ countLabel(row.count, row.countType) }}
            </template>
          </span>
        </div>
      </div>

      <p v-if="unaccounted > 0" class="text-[11px] leading-4 text-muted">
        {{ t('storageUsage.unaccounted', { bytes: formatBytes(unaccounted) }) }}
      </p>

      <div class="border-t border-border-c/60" />

      <div class="flex flex-col gap-1.5">
        <div class="flex items-center justify-between gap-3">
          <span class="text-xs font-semibold text-text">{{ t('storageUsage.localTitle') }}</span>
          <span class="text-[11px] text-muted">{{ t('storageUsage.localHint') }}</span>
        </div>
        <template v-if="localAvailable">
          <div class="flex items-center justify-between gap-3 text-xs">
            <span class="text-muted">{{ t('storageUsage.localFileCenter') }}</span>
            <span class="text-text-2">
              {{ formatBytes(localFileBytes) }} · {{ countLabel(localFileCount, 'files') }}
            </span>
          </div>
          <div class="flex items-center justify-between gap-3 text-xs">
            <span class="text-muted">{{ t('storageUsage.localKnowledge') }}</span>
            <span class="text-text-2">
              {{ formatBytes(localKnowledgeBytes) }} ·
              {{ countLabel(localKnowledgeCount, 'documents') }}
            </span>
          </div>
        </template>
        <p v-else class="text-[11px] leading-4 text-muted">
          {{ t('storageUsage.localUnavailable') }}
        </p>
      </div>

      <AppButton
        v-if="shouldShowUpgrade"
        variant="primary"
        size="small"
        class="mt-1 w-full"
        @click="emit('upgrade')"
      >
        {{ t('storageUsage.upgrade') }}
      </AppButton>
    </template>

    <div v-else class="flex flex-col gap-2">
      <div class="h-3 w-2/3 animate-pulse rounded bg-surface-2" />
      <div class="h-2 w-full animate-pulse rounded bg-surface-2" />
      <div class="h-2 w-1/2 animate-pulse rounded bg-surface-2" />
    </div>
  </AppCard>

  <div
    v-else
    v-bind="$attrs"
    class="storage-usage-inline flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1"
    data-testid="storage-usage-card"
    data-variant="inline"
  >
    <span class="text-xs font-semibold text-text">{{ t('storageUsage.title') }}</span>
    <template v-if="usage">
      <span class="text-xs text-text-2">{{ usedOfTotal }}</span>
      <span class="text-xs text-muted">{{ percent.toFixed(1) }}%</span>
      <AppTag
        v-if="status !== 'normal'"
        :variant="status === 'danger' ? 'danger' : 'warning'"
        size="small"
      >
        {{ statusLabel }}
      </AppTag>
    </template>
    <span v-else-if="failed" class="text-xs text-muted">
      {{ t('storageUsage.loadFailed') }}
    </span>
    <span v-else class="text-xs text-muted">{{ t('storageUsage.loading') }}</span>
    <span class="ml-auto text-xs text-muted">
      <template v-if="localAvailable">
        {{ t('storageUsage.localFileCenter') }} {{ formatBytes(localFileBytes) }}
      </template>
      <template v-else>{{ t('storageUsage.localUnavailable') }}</template>
    </span>
  </div>

  <KnowledgeStorageBreakdownModal v-model:visible="showKnowledgeBreakdown" />
</template>

<style scoped>
.storage-usage-card__bar {
  height: 6px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--aicss-surface-2, var(--aicss-accent-soft));
}

.storage-usage-card__fill {
  height: 100%;
  border-radius: inherit;
  background: var(--aicss-accent);
  transition: width 0.2s ease-out;
}

.storage-usage-card__fill.is-warning {
  background: var(--aicss-warning);
}

.storage-usage-card__fill.is-danger {
  background: var(--aicss-danger);
}

.storage-usage-card__link {
  display: inline-flex;
  min-width: 0;
  align-items: center;
  gap: 4px;
  color: var(--aicss-accent);
  text-align: left;
}

.storage-usage-card__link:hover {
  text-decoration: underline;
}

.storage-usage-card__chevron {
  font-size: 12px;
  line-height: 1;
}

.storage-usage-card__hint {
  color: var(--aicss-muted);
  font-size: 10px;
}
</style>
