<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { formatBytes } from '@/shared/utils/format-bytes'
import type { AdminStorageUsageSummary } from '@/admin/models/admin-storage'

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

const totalBytes = computed(() => Number(props.summary?.total_bytes || 0))
const totalFiles = computed(() => Number(props.summary?.total_files || 0))
const accountCount = computed(() => Number(props.summary?.account_count || 0))

const cloud = computed(() => props.summary?.cloud)
const local = computed(() => props.summary?.local)
const localTotalBytes = computed(
  () =>
    Number(local.value?.desktop_bytes || 0) +
    Number(local.value?.server_local_bytes || 0),
)
const localTotalFiles = computed(
  () =>
    Number(local.value?.desktop_count || 0) +
    Number(local.value?.server_local_count || 0),
)
const recycleBytes = computed(() => Number(props.summary?.recycle?.bytes || 0))
const recycleCount = computed(() => Number(props.summary?.recycle?.count || 0))
/** 构成条分母含回收站留存：这部分对象不在 total_bytes 里，但仍占存储。 */
const compositionTotalBytes = computed(() => totalBytes.value + recycleBytes.value)

/** 占比统一按 0-100 计算；total 为 0 时返回 0，避免 NaN。 */
const percent = (part: number, total: number) =>
  total > 0 ? Math.max(0, Math.min(100, (part / total) * 100)) : 0

const percentText = (part: number, total: number) => {
  const value = percent(part, total)
  if (value > 0 && value < 0.1) return '<0.1%'
  return `${value.toFixed(1)}%`
}

const compositionRows = computed(() => {
  const cloudData = cloud.value
  const rows = [
    {
      key: 'knowledge',
      label: t('admin.storage.usage.cloudKnowledge'),
      bytes: Number(cloudData?.knowledge_bytes || 0),
      count: Number(cloudData?.knowledge_count || 0),
    },
    {
      key: 'fileCenter',
      label: t('admin.storage.usage.cloudFileCenter'),
      bytes: Number(cloudData?.file_center_bytes || 0),
      count: Number(cloudData?.file_center_count || 0),
    },
    {
      key: 'cloudOther',
      label: t('admin.storage.usage.cloudOther'),
      bytes: Number(cloudData?.other_bytes || 0),
      count: Number(cloudData?.other_count || 0),
    },
    {
      key: 'local',
      label: t('admin.storage.usage.localTitle'),
      bytes: localTotalBytes.value,
      count: localTotalFiles.value,
    },
    {
      key: 'recycle',
      label: t('admin.storage.usage.recycle'),
      bytes: recycleBytes.value,
      count: recycleCount.value,
    },
  ]
  return rows.filter((row) => row.bytes > 0 || row.count > 0)
})

const cloudRows = computed(() => {
  const cloudData = cloud.value
  if (!cloudData) return []
  return [
    {
      key: 'fileCenter',
      label: t('admin.storage.usage.cloudFileCenter'),
      bytes: Number(cloudData.file_center_bytes || 0),
      count: Number(cloudData.file_center_count || 0),
    },
    {
      key: 'knowledge',
      label: t('admin.storage.usage.cloudKnowledge'),
      bytes: Number(cloudData.knowledge_bytes || 0),
      count: Number(cloudData.knowledge_count || 0),
    },
    {
      key: 'other',
      label: t('admin.storage.usage.cloudOther'),
      bytes: Number(cloudData.other_bytes || 0),
      count: Number(cloudData.other_count || 0),
    },
  ]
})

const localRows = computed(() => {
  const localData = local.value
  if (!localData) return []
  return [
    {
      key: 'desktop',
      label: t('admin.storage.usage.desktopFiles'),
      bytes: Number(localData.desktop_bytes || 0),
      count: Number(localData.desktop_count || 0),
    },
    {
      key: 'serverLocal',
      label: t('admin.storage.usage.serverLocal'),
      bytes: Number(localData.server_local_bytes || 0),
      count: Number(localData.server_local_count || 0),
    },
  ]
})

const cloudTotalBytes = computed(() => Number(cloud.value?.total_bytes || 0))
const cloudTotalFiles = computed(() => Number(cloud.value?.total_files || 0))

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

const topAccountRows = computed(() =>
  (props.summary?.top_accounts || []).slice(0, 5).map((account, index) => ({
    ...account,
    rank: index + 1,
    share: percent(Number(account.bytes || 0), totalBytes.value),
    shareText: percentText(Number(account.bytes || 0), totalBytes.value),
  })),
)

const topAccountShare = computed(() => {
  const first = props.summary?.top_accounts?.[0]
  return first ? percentText(Number(first.bytes || 0), totalBytes.value) : '0%'
})
</script>

<template>
  <AppCard
    variant="surface"
    padding="medium"
    class="admin-storage-usage"
    data-testid="admin-storage-usage-card"
  >
    <template #title>
      <div class="usage-header">
        <div class="min-w-0">
          <div class="usage-title">{{ t('admin.storage.usage.title') }}</div>
          <div class="usage-hint">{{ t('admin.storage.usage.hint') }}</div>
        </div>
        <AppButton variant="text" size="mini" :loading="loading" @click="emit('refresh')">
          {{ t('admin.storage.usage.refresh') }}
        </AppButton>
      </div>
    </template>

    <div v-if="failed" class="usage-state">
      <AppEmpty variant="inline" :title="t('admin.storage.usage.loadFailed')">
        <template #actions>
          <AppButton size="small" @click="emit('refresh')">
            {{ t('admin.storage.usage.retry') }}
          </AppButton>
        </template>
      </AppEmpty>
    </div>

    <template v-else-if="summary">
      <div v-if="totalBytes === 0 && totalFiles === 0" class="usage-state">
        <AppEmpty variant="inline" :title="t('admin.storage.usage.noData')" />
      </div>

      <template v-else>
        <!-- 三个核心指标：已用空间为主，文件/账号为辅 -->
        <div class="metric-grid">
          <div class="metric metric--primary">
            <span class="metric-label">{{ t('admin.storage.usage.usedSpace') }}</span>
            <strong class="metric-value">{{ formatBytes(totalBytes) }}</strong>
            <span class="metric-sub">
              {{ t('admin.storage.usage.cloudLocalSplit', {
                cloud: formatBytes(cloudTotalBytes),
                local: formatBytes(localTotalBytes),
              }) }}
            </span>
            <span v-if="recycleBytes > 0" class="metric-sub">
              {{ t('admin.storage.usage.recycleHint', {
                size: formatBytes(recycleBytes),
                count: recycleCount,
              }) }}
            </span>
          </div>
          <div class="metric">
            <span class="metric-label">{{ t('admin.storage.usage.objects') }}</span>
            <strong class="metric-value">{{ totalFiles }}</strong>
            <span class="metric-sub">
              {{ t('admin.storage.usage.cloudFileShare', {
                percent: percentText(cloudTotalFiles, totalFiles),
              }) }}
            </span>
          </div>
          <div class="metric">
            <span class="metric-label">{{ t('admin.storage.usage.accounts') }}</span>
            <strong class="metric-value">{{ accountCount }}</strong>
            <span class="metric-sub">
              {{ t('admin.storage.usage.topAccountShare', { percent: topAccountShare }) }}
            </span>
          </div>
        </div>

        <!-- 空间构成：一条可视化堆叠条 + 图例，替代原来的两列纯文本 -->
        <section class="usage-block">
          <div class="block-head">
            <h4>{{ t('admin.storage.usage.composition') }}</h4>
            <span class="block-meta">
              {{ formatBytes(totalBytes) }}
              <template v-if="recycleBytes > 0">
                + {{ t('admin.storage.usage.recycle') }} {{ formatBytes(recycleBytes) }}
              </template>
            </span>
          </div>
          <div class="stack-bar" role="img" :aria-label="t('admin.storage.usage.composition')">
            <span
              v-for="(row, index) in compositionRows"
              :key="row.key"
              class="stack-seg"
              :class="`stack-seg--${index % 4}`"
              :style="{ width: `${percent(row.bytes, compositionTotalBytes)}%` }"
              :title="`${row.label} ${formatBytes(row.bytes)} ${percentText(row.bytes, compositionTotalBytes)}`"
            />
          </div>
          <div class="legend">
            <div v-for="(row, index) in compositionRows" :key="row.key" class="legend-item">
              <span class="legend-dot" :class="`stack-seg--${index % 4}`" />
              <span class="legend-label">{{ row.label }}</span>
              <span class="legend-value">{{ formatBytes(row.bytes) }}</span>
              <span class="legend-percent">{{ percentText(row.bytes, compositionTotalBytes) }}</span>
            </div>
          </div>
        </section>

        <div class="detail-grid">
          <section class="detail-card">
            <div class="block-head">
              <h4>{{ t('admin.storage.usage.cloudTitle') }}</h4>
              <span class="block-meta">
                {{ formatBytes(cloudTotalBytes) }} · {{ t('admin.storage.usage.filesShort', { count: cloudTotalFiles }) }}
              </span>
            </div>
            <div v-for="row in cloudRows" :key="row.key" class="detail-row">
              <div class="detail-row-head">
                <span class="detail-label">{{ row.label }}</span>
                <span class="detail-value">{{ formatBytes(row.bytes) }}</span>
              </div>
              <div class="track">
                <span
                  class="track-fill track-fill--cloud"
                  :style="{ width: `${percent(row.bytes, cloudTotalBytes)}%` }"
                />
              </div>
              <div class="detail-row-foot">
                <span>{{ t('admin.storage.usage.filesShort', { count: row.count }) }}</span>
                <span>{{ percentText(row.bytes, cloudTotalBytes) }}</span>
              </div>
            </div>
          </section>

          <section class="detail-card">
            <div class="block-head">
              <h4>{{ t('admin.storage.usage.localTitle') }}</h4>
              <span class="block-meta">
                {{ formatBytes(localTotalBytes) }} · {{ t('admin.storage.usage.filesShort', { count: localTotalFiles }) }}
              </span>
            </div>
            <div v-for="row in localRows" :key="row.key" class="detail-row">
              <div class="detail-row-head">
                <span class="detail-label">{{ row.label }}</span>
                <span class="detail-value">{{ formatBytes(row.bytes) }}</span>
              </div>
              <div class="track">
                <span
                  class="track-fill track-fill--local"
                  :style="{ width: `${percent(row.bytes, localTotalBytes)}%` }"
                />
              </div>
              <div class="detail-row-foot">
                <span>{{ t('admin.storage.usage.filesShort', { count: row.count }) }}</span>
                <span>{{ percentText(row.bytes, localTotalBytes) }}</span>
              </div>
            </div>
          </section>
        </div>

        <section class="usage-block">
          <div class="block-head">
            <h4>{{ t('admin.storage.usage.topAccounts') }}</h4>
            <span class="block-meta">{{ t('admin.storage.usage.topCount', { count: topAccountRows.length }) }}</span>
          </div>
          <ol v-if="topAccountRows.length" class="account-list">
            <li v-for="account in topAccountRows" :key="account.account_id" class="account-row">
              <span class="account-rank">{{ account.rank }}</span>
              <div class="account-main">
                <div class="account-line">
                  <span class="account-name">{{ account.name || t('admin.storage.usage.unknownAccount') }}</span>
                  <span class="account-bytes">{{ formatBytes(account.bytes) }}</span>
                </div>
                <div class="track">
                  <span class="track-fill track-fill--account" :style="{ width: `${account.share}%` }" />
                </div>
              </div>
              <div class="account-meta">
                <span>{{ t('admin.storage.usage.filesShort', { count: account.files }) }}</span>
                <span>{{ account.shareText }}</span>
              </div>
            </li>
          </ol>
          <p v-else class="usage-empty-text">{{ t('admin.storage.usage.noAccounts') }}</p>
        </section>

        <div v-if="backendRows.length" class="backend-row">
          <span class="backend-label">{{ t('admin.storage.usage.backendInline') }}</span>
          <AppTag
            v-for="row in backendRows"
            :key="row.backend"
            variant="neutral"
            size="small"
          >
            {{ row.label }} · {{ formatBytes(row.size) }} · {{ row.count }}
          </AppTag>
        </div>
      </template>
    </template>

    <div v-else class="skeleton">
      <div class="skeleton-metrics">
        <div class="skeleton-block skeleton-block--lg" />
        <div class="skeleton-block" />
        <div class="skeleton-block" />
      </div>
      <div class="skeleton-line" />
      <div class="skeleton-line skeleton-line--short" />
    </div>
  </AppCard>
</template>

<style scoped>
.usage-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
}
.usage-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--aicss-text);
}
.usage-hint {
  margin-top: 2px;
  font-size: 11px;
  line-height: 16px;
  color: var(--aicss-text-muted);
}
.usage-state {
  padding: 18px 0;
}
.metric-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
}
.metric {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 14px 16px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface-2);
}
.metric--primary {
  border-color: color-mix(in srgb, var(--aicss-accent) 35%, var(--aicss-border));
  background: color-mix(in srgb, var(--aicss-accent) 7%, var(--aicss-surface-2));
}
.metric-label {
  font-size: 11px;
  color: var(--aicss-text-muted);
}
.metric-value {
  font-size: 22px;
  line-height: 1.15;
  font-weight: 600;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.metric--primary .metric-value {
  font-size: 26px;
  color: var(--aicss-accent);
}
.metric-sub {
  font-size: 11px;
  color: var(--aicss-text-muted);
}
.usage-block {
  margin-top: 20px;
}
.block-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}
.block-head h4 {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-text);
}
.block-meta {
  font-size: 11px;
  color: var(--aicss-text-muted);
  font-variant-numeric: tabular-nums;
}
.stack-bar {
  display: flex;
  width: 100%;
  height: 10px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--aicss-surface-2);
}
.stack-seg {
  height: 100%;
  min-width: 2px;
  background: var(--aicss-accent);
}
.stack-seg--0 {
  opacity: 1;
}
.stack-seg--1 {
  opacity: 0.72;
}
.stack-seg--2 {
  opacity: 0.46;
}
.stack-seg--3 {
  opacity: 0.26;
}
.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 22px;
  margin-top: 10px;
}
.legend-item {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  font-size: 12px;
}
.legend-dot {
  width: 8px;
  height: 8px;
  border-radius: 999px;
  background: var(--aicss-accent);
}
.legend-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--aicss-text-2);
}
.legend-value {
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.legend-percent {
  min-width: 46px;
  text-align: right;
  color: var(--aicss-text-muted);
  font-variant-numeric: tabular-nums;
}
.detail-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
  margin-top: 20px;
}
.detail-card {
  padding: 14px 16px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface);
}
.detail-row + .detail-row {
  margin-top: 12px;
}
.detail-row-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}
.detail-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--aicss-text-2);
}
.detail-value {
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.track {
  width: 100%;
  height: 4px;
  margin-top: 6px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--aicss-surface-2);
}
.track-fill {
  display: block;
  height: 100%;
  min-width: 2px;
  border-radius: 999px;
  background: var(--aicss-accent);
}
.track-fill--cloud {
  opacity: 0.9;
}
.track-fill--local {
  opacity: 0.55;
}
.track-fill--account {
  opacity: 0.8;
}
.detail-row-foot {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  margin-top: 4px;
  font-size: 11px;
  color: var(--aicss-text-muted);
  font-variant-numeric: tabular-nums;
}
.account-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.account-row {
  display: grid;
  grid-template-columns: 24px minmax(0, 1fr) auto;
  align-items: center;
  gap: 10px;
}
.account-rank {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  color: var(--aicss-text-muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
.account-main {
  min-width: 0;
}
.account-line {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}
.account-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--aicss-text);
}
.account-bytes {
  flex-shrink: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.account-meta {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  min-width: 62px;
  font-size: 11px;
  color: var(--aicss-text-muted);
  font-variant-numeric: tabular-nums;
}
.usage-empty-text {
  margin: 0;
  font-size: 12px;
  color: var(--aicss-text-muted);
}
.backend-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 18px;
  padding-top: 12px;
  border-top: 1px solid var(--aicss-border);
}
.backend-label {
  font-size: 11px;
  color: var(--aicss-text-muted);
}
.skeleton {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.skeleton-metrics {
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
}
.skeleton-block {
  height: 76px;
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface-2);
  animation: pulse 1.4s ease-in-out infinite;
}
.skeleton-line {
  width: 100%;
  height: 10px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  animation: pulse 1.4s ease-in-out infinite;
}
.skeleton-line--short {
  width: 55%;
}
@keyframes pulse {
  0%,
  100% {
    opacity: 0.55;
  }
  50% {
    opacity: 1;
  }
}
@media (max-width: 900px) {
  .metric-grid,
  .detail-grid,
  .skeleton-metrics {
    grid-template-columns: minmax(0, 1fr);
  }
  .legend {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
