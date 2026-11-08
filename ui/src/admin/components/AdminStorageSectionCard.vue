<script setup lang="ts">
/**
 * admin 板块占用卡（回收站 / 知识库）。
 *
 * 管理端不做容量计费，因此没有「上限/百分比配额」概念；这里只展示
 * 当前板块占用的字节数与数量，并以「占平台对象」的比例条表达体量。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import { formatBytes } from '@/shared/utils/format-bytes'

export type AdminStorageSection = 'recycle' | 'knowledge'

const props = withDefaults(
  defineProps<{
    section: AdminStorageSection
    bytes?: number
    count?: number
    /** 平台对象总量（不含板块自身时传 total_bytes；回收站会与其相加作为分母） */
    platformBytes?: number
    loading?: boolean
    failed?: boolean
  }>(),
  {
    bytes: 0,
    count: 0,
    platformBytes: 0,
    loading: false,
    failed: false,
  },
)

const emit = defineEmits<{ refresh: [] }>()
const { t } = useI18n()

const title = computed(() =>
  props.section === 'recycle'
    ? t('admin.storage.usage.sectionRecycle')
    : t('admin.storage.usage.sectionKnowledge'),
)

const totalBytes = computed(() => Number(props.bytes || 0))
const totalCount = computed(() => Number(props.count || 0))

const share = computed(() => {
  const platform = Number(props.platformBytes || 0) + Number(props.bytes || 0)
  if (platform <= 0) return 0
  return Math.min(100, Math.max(0, (Number(props.bytes || 0) / platform) * 100))
})

const shareText = computed(() => `${share.value.toFixed(1)}%`)
</script>

<template>
  <AppCard
    variant="surface"
    padding="medium"
    class="admin-storage-section"
    data-testid="admin-storage-section-card"
  >
    <template #title>
      <div class="flex min-w-0 items-center justify-between gap-2">
        <div class="min-w-0">
          <div class="truncate text-sm font-semibold text-text">{{ title }}</div>
          <div class="text-xs text-muted">{{ t('admin.storage.usage.sectionHint') }}</div>
        </div>
        <AppButton variant="text" size="mini" :loading="loading" @click="emit('refresh')">
          {{ t('admin.storage.usage.refresh') }}
        </AppButton>
      </div>
    </template>

    <div v-if="failed" class="text-xs text-muted">
      {{ t('admin.storage.usage.loadFailed') }}
    </div>

    <div v-else class="flex flex-col gap-2">
      <div class="flex items-end justify-between gap-3">
        <strong class="text-xl font-semibold text-text">{{ formatBytes(totalBytes) }}</strong>
        <span class="text-xs text-muted">
          {{ t('admin.storage.usage.filesShort', { count: totalCount }) }}
        </span>
      </div>

      <div class="h-1.5 overflow-hidden rounded-full bg-surface-2" aria-hidden="true">
        <span class="block h-full rounded-full bg-brand" :style="{ width: `${share}%` }" />
      </div>

      <span class="text-xs text-muted">
        {{ t('admin.storage.usage.sectionShare', { percent: shareText }) }}
      </span>

      <span v-if="section === 'recycle' && totalBytes > 0" class="text-xs text-muted">
        {{ t('admin.storage.usage.recycleHint', { size: formatBytes(totalBytes), count: totalCount }) }}
      </span>
    </div>
  </AppCard>
</template>
