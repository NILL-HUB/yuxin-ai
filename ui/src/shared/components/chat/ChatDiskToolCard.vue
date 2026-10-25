<script setup lang="ts">
/**
 * 磁盘作业卡（对话 UI 组件层）：清理 / 软件搬家 / 磁盘整理的现状 + 操作面板。
 *
 * 数据来自工具声明（`disk_card`，见 api 侧 os_disk_cleanup / os_app_mover / os_disk_defrag）：
 * 工具只声明现状数据，本组件负责渲染与把用户选择**变成一条对话指令**发回给小钰
 * （与 `user_action` 同一条「工具声明 → 前端渲染」机制）。
 *
 * 设计取向：用户一眼看清「现在什么情况 / 可释放多少 / 哪些能动」，再用按钮把选择交回给小钰——
 * 破坏性动作仍走既有审批卡（本组件只发指令，不直接调用 worker）。
 */
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import ChatCollapsibleCard from './ChatCollapsibleCard.vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppTag from '@/shared/components/AppTag.vue'
import type { DiskCardDrive, DiskCardItem, DiskCardPayload, TaskProgressPayload } from '@/shared/views/chat-stream'

const props = defineProps<{
  payload: TaskProgressPayload
}>()

const emit = defineEmits<{ (e: 'send', text: string): void }>()

const { t } = useI18n()

const card = computed<DiskCardPayload>(() => (props.payload.disk_card || {}) as DiskCardPayload)
const kind = computed(() => String(card.value.kind || ''))
const op = computed(() => String(card.value.op || ''))

const title = computed(() => {
  if (kind.value === 'cleanup') return t('chat.disk.cleanupTitle')
  if (kind.value === 'mover') return t('chat.disk.moverTitle')
  if (kind.value === 'defrag') return t('chat.disk.defragTitle')
  return String(props.payload.tool_label || '')
})

const status = computed(() => {
  const raw = String(props.payload.status || '')
  return ['pending', 'running', 'success', 'error'].includes(raw)
    ? (raw as 'pending' | 'running' | 'success' | 'error')
    : 'success'
})

const iconComponent = computed(() => {
  if (kind.value === 'mover') return 'icon-swap'
  if (kind.value === 'defrag') return 'icon-storage'
  return 'icon-delete'
})

/** 体积格式化（B/KB/MB/GB/TB，保留一位小数）。 */
const formatBytes = (bytes: unknown): string => {
  const value = Number(bytes || 0)
  if (!Number.isFinite(value) || value <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let size = value
  let index = 0
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024
    index += 1
  }
  const digits = index === 0 ? 0 : 1
  return `${size.toFixed(digits)} ${units[index]}`
}

const formatNumber = (value: unknown): string => Number(value || 0).toLocaleString()

const formatDuration = (seconds: unknown): string => {
  const total = Math.max(0, Math.round(Number(seconds || 0)))
  if (total < 60) return t('chat.disk.durationSeconds', { count: total })
  const minutes = Math.floor(total / 60)
  if (minutes < 60) return t('chat.disk.durationMinutes', { count: minutes })
  return t('chat.disk.durationHours', { count: Math.round(minutes / 60) })
}

const formatTime = (timestamp: unknown): string => {
  const seconds = Number(timestamp || 0)
  if (!seconds) return ''
  try {
    return new Date(seconds * 1000).toLocaleString()
  } catch {
    return ''
  }
}

// ── 清理：分类勾选 ────────────────────────────────────────────────────────────
const cleanupItems = computed<DiskCardItem[]>(() => (card.value.items || []) as DiskCardItem[])
const selectableItems = computed(() => cleanupItems.value.filter((item) => !item.report_only))
const reportItems = computed(() => cleanupItems.value.filter((item) => item.report_only))
const selectedIds = ref<string[]>([])

watch(
  () => card.value,
  () => {
    selectedIds.value = selectableItems.value
      .filter((item) => item.selected)
      .map((item) => String(item.id || ''))
  },
  { immediate: true, deep: true },
)

const toggleItem = (id: string) => {
  const key = String(id || '')
  if (!key) return
  selectedIds.value = selectedIds.value.includes(key)
    ? selectedIds.value.filter((item) => item !== key)
    : [...selectedIds.value, key]
}

const selectedBytes = computed(() =>
  cleanupItems.value
    .filter((item) => selectedIds.value.includes(String(item.id || '')))
    .reduce((total, item) => total + Number(item.size_bytes || 0), 0),
)

const selectedLabels = computed(() =>
  cleanupItems.value
    .filter((item) => selectedIds.value.includes(String(item.id || '')))
    .map((item) => String(item.label || item.id || '')),
)

const runClean = () => {
  if (selectedIds.value.length === 0) return
  emit(
    'send',
    t('chat.disk.cleanupInstruction', {
      categories: selectedLabels.value.join('、'),
      size: formatBytes(selectedBytes.value),
    }),
  )
}

const rescan = () => emit('send', t('chat.disk.cleanupRescanInstruction'))

// ── 搬家：目标盘 + 候选程序勾选 ───────────────────────────────────────────────
const moverItems = computed(() => (card.value.items || []) as DiskCardItem[])
const drives = computed<DiskCardDrive[]>(() => (card.value.drives || []) as DiskCardDrive[])
const targetDrives = computed(() => drives.value.filter((drive) => !drive.is_system_drive))
const targetDrive = ref('')
watch(
  targetDrives,
  (list) => {
    if (!targetDrive.value && list.length > 0) targetDrive.value = String(list[0].drive || '')
  },
  { immediate: true },
)

const selectedApps = ref<string[]>([])
watch(
  () => card.value,
  () => {
    selectedApps.value = moverItems.value
      .filter((item) => item.movable)
      .slice(0, 1)
      .map((item) => String(item.install_dir || ''))
  },
  { immediate: true, deep: true },
)

const toggleApp = (installDir: string) => {
  const key = String(installDir || '')
  if (!key) return
  selectedApps.value = selectedApps.value.includes(key)
    ? selectedApps.value.filter((item) => item !== key)
    : [...selectedApps.value, key]
}

const selectedAppRows = computed(() =>
  moverItems.value.filter((item) => selectedApps.value.includes(String(item.install_dir || ''))),
)

const selectedAppBytes = computed(() =>
  selectedAppRows.value.reduce((total, item) => total + Number(item.size_bytes || 0), 0),
)

const defaultTargetRoot = computed(() => {
  const drive = targetDrive.value || String(targetDrives.value[0]?.drive || '')
  return drive ? t('chat.disk.moverTargetRoot', { drive }) : ''
})

const runMove = () => {
  if (selectedAppRows.value.length === 0 || !defaultTargetRoot.value) return
  if (selectedAppRows.value.length === 1) {
    const row = selectedAppRows.value[0]
    emit(
      'send',
      t('chat.disk.moverMoveInstruction', {
        name: String(row.name || ''),
        src: String(row.install_dir || ''),
        target: defaultTargetRoot.value,
        size: formatBytes(row.size_bytes),
      }),
    )
    return
  }
  emit(
    'send',
    t('chat.disk.moverMoveBatchInstruction', {
      target: defaultTargetRoot.value,
      names: selectedAppRows.value.map((row) => String(row.name || '')).join('、'),
      size: formatBytes(selectedAppBytes.value),
    }),
  )
}

const rescanApps = () =>
  emit('send', t('chat.disk.moverRescanInstruction', { drive: String(card.value.source_drive || 'C:') }))

const listMoves = () => emit('send', t('chat.disk.moverListInstruction'))

const rollbackMove = (moveId: string, name: string) =>
  emit('send', t('chat.disk.moverRollbackInstruction', { name, id: moveId }))

// ── 整理：分析结果 + 优化 ─────────────────────────────────────────────────────
const mediaLabel = computed(() => {
  const media = String(card.value.media_type || '')
  if (media === 'ssd') return t('chat.disk.mediaSsd')
  if (media === 'hdd') return t('chat.disk.mediaHdd')
  return t('chat.disk.mediaUnknown')
})

const fragmentation = computed(() => card.value.fragmentation_percent)

const modeLabel = (mode: string) => {
  const key = `chat.disk.mode_${mode || 'auto'}`
  const label = t(key)
  return label === key ? mode : label
}

const runOptimize = () =>
  emit(
    'send',
    t('chat.disk.defragOptimizeInstruction', {
      drive: String(card.value.drive || 'C:'),
      mode: modeLabel(String(card.value.mode || 'auto')),
    }),
  )

const analyzeDrive = (drive?: string) =>
  emit(
    'send',
    t('chat.disk.defragAnalyzeInstruction', { drive: String(drive || card.value.drive || 'C:') }),
  )

const showMoverScan = computed(() => kind.value === 'mover' && op.value === 'scan')
const showMoverDrives = computed(() => kind.value === 'mover' && op.value === 'list_drives')
const showMoverMoves = computed(() => kind.value === 'mover' && op.value === 'list_moves')
const showMoverResult = computed(
  () => kind.value === 'mover' && ['move', 'rollback'].includes(op.value),
)
const showDefragAnalysis = computed(
  () => kind.value === 'defrag' && ['analyze', 'optimize'].includes(op.value),
)
const showDefragVolumes = computed(() => kind.value === 'defrag' && op.value === 'list_volumes')
const showDefragRuns = computed(() => kind.value === 'defrag' && op.value === 'status')
const showCleanup = computed(() => kind.value === 'cleanup')
const cleanupDone = computed(() => kind.value === 'cleanup' && op.value === 'clean')

/** 搬家执行结果里的错误列表（`card.result` 是松散结构，统一在 computed 里收窄）。 */
const moveErrors = computed<string[]>(() => {
  const raw = card.value.result?.errors
  return Array.isArray(raw) ? raw.map((item) => String(item)) : []
})

const riskVariant = (risk?: string): 'success' | 'warning' | 'neutral' => {
  if (risk === 'safe') return 'success'
  if (risk === 'moderate') return 'warning'
  return 'neutral'
}

const linkVariant = (state?: string): 'success' | 'warning' | 'neutral' => {
  if (state === 'junction_ok') return 'success'
  if (state === 'junction_dangling') return 'warning'
  return 'neutral'
}
</script>

<template>
  <ChatCollapsibleCard
    :title="title"
    :status="status"
    :duration-ms="Number(payload.duration_ms || 0)"
    :collapsible="true"
    :default-open="true"
    data-test="chat-disk-tool-card"
  >
    <template #icon>
      <component :is="iconComponent" />
    </template>

    <!-- ── 清理 ─────────────────────────────────────────────────────────── -->
    <div v-if="showCleanup" class="disk-card" data-test="disk-card-cleanup">
      <div class="disk-card__summary">
        <template v-if="cleanupDone">
          <span class="disk-card__headline" data-test="disk-card-cleaned">
            {{
              t('chat.disk.cleanupDone', {
                size: formatBytes(Number(card.result?.deleted_bytes || 0)),
                count: formatNumber(Number(card.result?.deleted_files || 0)),
              })
            }}
          </span>
          <AppTag v-if="Number(card.result?.locked_files || 0) > 0" variant="warning">
            {{ t('chat.disk.cleanupLocked', { count: formatNumber(Number(card.result?.locked_files || 0)) }) }}
          </AppTag>
        </template>
        <template v-else>
          <span class="disk-card__headline">
            {{ t('chat.disk.cleanupReclaimable', { size: formatBytes(card.total_bytes) }) }}
          </span>
          <span class="disk-card__sub">
            {{ t('chat.disk.cleanupFiles', { count: formatNumber(card.total_files) }) }}
          </span>
        </template>
        <AppTag v-if="card.free_bytes_before && card.free_bytes_before > 0" variant="neutral">
          {{ t('chat.disk.freeBefore', { size: formatBytes(card.free_bytes_before) }) }}
        </AppTag>
      </div>

      <ul class="disk-card__list">
        <li
          v-for="item in selectableItems"
          :key="item.id"
          class="disk-card__row"
          :data-test="`disk-card-item-${item.id}`"
        >
          <label class="disk-card__check">
            <input
              type="checkbox"
              :checked="selectedIds.includes(String(item.id || ''))"
              :disabled="cleanupDone"
              @change="toggleItem(String(item.id || ''))"
            />
          </label>
          <span class="disk-card__name">{{ item.label }}</span>
          <AppTag :variant="riskVariant(item.risk)" size="small">
            {{ t(`chat.disk.risk_${item.risk || 'safe'}`) }}
          </AppTag>
          <span class="disk-card__meta">
            {{ formatBytes(item.size_bytes) }} · {{ formatNumber(item.files) }}
          </span>
        </li>
      </ul>

      <div v-if="reportItems.length > 0" class="disk-card__reports" data-test="disk-card-report-only">
        <span class="disk-card__reports-title">{{ t('chat.disk.reportOnlyTitle') }}</span>
        <div v-for="item in reportItems" :key="item.id" class="disk-card__report-row">
          <span class="disk-card__name">{{ item.label }}</span>
          <span class="disk-card__meta">{{ formatBytes(item.size_bytes) }}</span>
          <AppTag variant="neutral" size="small">{{ t('chat.disk.reportOnlyTag') }}</AppTag>
        </div>
      </div>

      <div class="disk-card__actions">
        <AppButton
          v-if="!cleanupDone"
          variant="primary"
          size="small"
          :disabled="selectedIds.length === 0"
          data-test="disk-card-clean"
          @click="runClean"
        >
          {{
            t('chat.disk.cleanupSelected', {
              count: selectedIds.length,
              size: formatBytes(selectedBytes),
            })
          }}
        </AppButton>
        <AppButton variant="outline" size="small" data-test="disk-card-rescan" @click="rescan">
          {{ t('chat.disk.rescan') }}
        </AppButton>
      </div>
    </div>

    <!-- ── 软件搬家：扫描结果 ─────────────────────────────────────────────── -->
    <div v-else-if="showMoverScan" class="disk-card" data-test="disk-card-mover-scan">
      <div class="disk-card__summary">
        <span class="disk-card__headline">
          {{ t('chat.disk.moverCandidateCount', { count: moverItems.filter((item) => item.movable).length }) }}
        </span>
        <AppTag v-if="targetDrives.length > 0" variant="neutral">
          {{ t('chat.disk.moverTargetHint', { size: formatBytes(targetDrives[0]?.free_bytes) }) }}
        </AppTag>
      </div>

      <div v-if="targetDrives.length > 0" class="disk-card__drives" data-test="disk-card-target-drives">
        <span class="disk-card__drives-label">{{ t('chat.disk.moverTargetLabel') }}</span>
        <button
          v-for="drive in targetDrives"
          :key="String(drive.drive)"
          type="button"
          class="disk-card__drive"
          :class="{ 'disk-card__drive--active': targetDrive === String(drive.drive) }"
          @click="targetDrive = String(drive.drive || '')"
        >
          {{ drive.drive }} · {{ formatBytes(drive.free_bytes) }}
        </button>
      </div>

      <ul class="disk-card__list">
        <li
          v-for="item in moverItems.slice(0, 8)"
          :key="String(item.install_dir)"
          class="disk-card__row"
          :data-test="`disk-card-app-${item.name}`"
        >
          <label class="disk-card__check">
            <input
              type="checkbox"
              :checked="selectedApps.includes(String(item.install_dir || ''))"
              :disabled="!item.movable"
              @change="toggleApp(String(item.install_dir || ''))"
            />
          </label>
          <span class="disk-card__name">{{ item.name }}</span>
          <AppTag v-if="item.link_state === 'junction_ok'" variant="success" size="small">
            {{ t('chat.disk.moverLinked') }}
          </AppTag>
          <AppTag v-else-if="Number(item.running || 0) > 0" variant="warning" size="small">
            {{ t('chat.disk.moverRunning') }}
          </AppTag>
          <span class="disk-card__meta">
            {{ formatBytes(item.size_bytes) }} · {{ item.install_dir }}
          </span>
        </li>
      </ul>
      <div v-if="moverItems.length > 8" class="disk-card__more">
        {{ t('chat.disk.moreItems', { count: moverItems.length - 8 }) }}
      </div>

      <div v-if="(card.rejected || []).length > 0" class="disk-card__reports">
        <span class="disk-card__reports-title">
          {{ t('chat.disk.moverRejectedTitle', { count: (card.rejected || []).length }) }}
        </span>
        <div v-for="row in (card.rejected || []).slice(0, 4)" :key="String(row.name)" class="disk-card__report-row">
          <span class="disk-card__name">{{ row.name }}</span>
          <span class="disk-card__meta">{{ row.reason }}</span>
        </div>
      </div>

      <div class="disk-card__actions">
        <AppButton
          variant="primary"
          size="small"
          :disabled="selectedAppRows.length === 0 || !defaultTargetRoot"
          data-test="disk-card-move"
          @click="runMove"
        >
          {{
            t('chat.disk.moverMoveButton', {
              target: targetDrive || '—',
              size: formatBytes(selectedAppBytes),
            })
          }}
        </AppButton>
        <AppButton variant="outline" size="small" data-test="disk-card-mover-rescan" @click="rescanApps">
          {{ t('chat.disk.rescan') }}
        </AppButton>
        <AppButton variant="text" size="small" data-test="disk-card-mover-list" @click="listMoves">
          {{ t('chat.disk.moverViewMoves') }}
        </AppButton>
      </div>
    </div>

    <!-- ── 软件搬家：目标盘列表 ───────────────────────────────────────────── -->
    <div v-else-if="showMoverDrives" class="disk-card" data-test="disk-card-mover-drives">
      <ul class="disk-card__list">
        <li v-for="drive in drives" :key="String(drive.drive)" class="disk-card__row">
          <span class="disk-card__name">{{ drive.drive }}</span>
          <AppTag v-if="drive.is_system_drive" variant="neutral" size="small">
            {{ t('chat.disk.systemDrive') }}
          </AppTag>
          <span class="disk-card__meta">
            {{ t('chat.disk.driveFree', { free: formatBytes(drive.free_bytes), total: formatBytes(drive.total_bytes) }) }}
          </span>
        </li>
      </ul>
    </div>

    <!-- ── 软件搬家：历史记录（可搬回） ──────────────────────────────────── -->
    <div v-else-if="showMoverMoves" class="disk-card" data-test="disk-card-mover-moves">
      <div v-if="(card.moves || []).length === 0" class="disk-card__empty">
        {{ t('chat.disk.moverNoMoves') }}
      </div>
      <ul v-else class="disk-card__list">
        <li v-for="move in card.moves || []" :key="String(move.id)" class="disk-card__row">
          <span class="disk-card__name">{{ move.name }}</span>
          <AppTag
            v-if="move.status === 'moved'"
            :variant="linkVariant(move.link_state)"
            size="small"
          >
            {{ move.link_state === 'junction_ok' ? t('chat.disk.moverLinkOk') : t('chat.disk.moverLinkBroken') }}
          </AppTag>
          <span class="disk-card__meta">{{ move.dst }}</span>
          <AppButton
            v-if="move.status === 'moved'"
            variant="text"
            status="danger"
            size="mini"
            data-test="disk-card-mover-rollback"
            @click="rollbackMove(String(move.id), String(move.name))"
          >
            {{ t('chat.disk.moverRollback') }}
          </AppButton>
        </li>
      </ul>
    </div>

    <!-- ── 软件搬家：执行结果 ─────────────────────────────────────────────── -->
    <div v-else-if="showMoverResult" class="disk-card" data-test="disk-card-mover-result">
      <div class="disk-card__summary">
        <span class="disk-card__headline">
          {{
            op === 'rollback'
              ? t('chat.disk.moverRolledBack', { name: String(card.result?.name || '') })
              : t('chat.disk.moverMoved', { name: String(card.result?.name || '') })
          }}
        </span>
        <span class="disk-card__sub">
          {{ card.result?.src }} → {{ card.result?.dst }}
        </span>
      </div>
      <div v-if="moveErrors.length > 0" class="disk-card__reports">
        <div v-for="row in moveErrors" :key="row" class="disk-card__report-row">
          <span class="disk-card__meta">{{ row }}</span>
        </div>
      </div>
      <div class="disk-card__actions">
        <AppButton variant="text" size="small" data-test="disk-card-mover-list" @click="listMoves">
          {{ t('chat.disk.moverViewMoves') }}
        </AppButton>
      </div>
    </div>

    <!-- ── 磁盘整理：分析 / 优化 ─────────────────────────────────────────── -->
    <div v-else-if="showDefragAnalysis" class="disk-card" data-test="disk-card-defrag">
      <div class="disk-card__summary">
        <span class="disk-card__headline">
          {{ card.drive }}
          <template v-if="fragmentation !== null && fragmentation !== undefined">
            · {{ t('chat.disk.defragFragmentation', { percent: Number(fragmentation).toFixed(0) }) }}
          </template>
        </span>
        <AppTag variant="neutral" size="small">{{ mediaLabel }}</AppTag>
        <AppTag v-if="card.volume?.free_bytes" variant="neutral" size="small">
          {{ t('chat.disk.driveFree', { free: formatBytes(card.volume?.free_bytes), total: formatBytes(card.volume?.total_bytes) }) }}
        </AppTag>
      </div>
      <p v-if="card.recommendation" class="disk-card__hint">{{ card.recommendation }}</p>
      <p v-if="card.needs_admin" class="disk-card__warn" data-test="disk-card-needs-admin">
        {{ t('chat.disk.defragNeedsAdmin') }}
      </p>
      <div v-if="(card.runs || []).length > 0" class="disk-card__reports">
        <span class="disk-card__reports-title">{{ t('chat.disk.defragLastRun') }}</span>
        <div class="disk-card__report-row">
          <span class="disk-card__meta">
            {{ formatTime(card.runs?.[0]?.started_at) }} ·
            {{ modeLabel(String(card.runs?.[0]?.mode || 'auto')) }} ·
            {{ formatDuration(card.runs?.[0]?.duration_seconds) }}
          </span>
        </div>
      </div>
      <div class="disk-card__actions">
        <AppButton
          variant="primary"
          size="small"
          :disabled="Boolean(card.needs_admin)"
          data-test="disk-card-defrag-optimize"
          @click="runOptimize"
        >
          {{ t('chat.disk.defragOptimize', { mode: modeLabel(String(card.mode || 'auto')) }) }}
        </AppButton>
        <AppButton variant="outline" size="small" data-test="disk-card-defrag-analyze" @click="analyzeDrive()">
          {{ t('chat.disk.defragAnalyze') }}
        </AppButton>
      </div>
    </div>

    <!-- ── 磁盘整理：可整理盘列表 ─────────────────────────────────────────── -->
    <div v-else-if="showDefragVolumes" class="disk-card" data-test="disk-card-defrag-volumes">
      <ul class="disk-card__list">
        <li v-for="volume in card.volumes || []" :key="String(volume.drive)" class="disk-card__row">
          <span class="disk-card__name">{{ volume.drive }}</span>
          <AppTag v-if="volume.is_system_drive" variant="neutral" size="small">
            {{ t('chat.disk.systemDrive') }}
          </AppTag>
          <span class="disk-card__meta">
            {{ volume.filesystem }} · {{ formatBytes(volume.free_bytes) }} / {{ formatBytes(volume.total_bytes) }}
          </span>
          <AppButton
            variant="text"
            size="mini"
            :data-test="`disk-card-analyze-${volume.drive}`"
            @click="analyzeDrive(String(volume.drive))"
          >
            {{ t('chat.disk.defragAnalyze') }}
          </AppButton>
        </li>
      </ul>
    </div>

    <!-- ── 磁盘整理：历史记录 ─────────────────────────────────────────────── -->
    <div v-else-if="showDefragRuns" class="disk-card" data-test="disk-card-defrag-runs">
      <div v-if="(card.runs || []).length === 0" class="disk-card__empty">
        {{ t('chat.disk.defragNoRuns') }}
      </div>
      <ul v-else class="disk-card__list">
        <li v-for="run in card.runs || []" :key="`${run.drive}-${run.started_at}`" class="disk-card__row">
          <span class="disk-card__name">{{ run.drive }}</span>
          <AppTag :variant="run.ok ? 'success' : 'warning'" size="small">
            {{ run.ok ? t('chat.disk.defragRunOk') : t('chat.disk.defragRunFailed') }}
          </AppTag>
          <span class="disk-card__meta">
            {{ formatTime(run.started_at) }} · {{ modeLabel(String(run.mode || 'auto')) }} ·
            {{ formatDuration(run.duration_seconds) }}
          </span>
        </li>
      </ul>
    </div>
  </ChatCollapsibleCard>
</template>

<style scoped>
.disk-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 12px;
  color: var(--aicss-text);
}

.disk-card__summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.disk-card__headline {
  font-weight: 600;
}

.disk-card__sub,
.disk-card__meta {
  color: var(--aicss-text-secondary, var(--aicss-text));
  opacity: 0.8;
}

.disk-card__list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.disk-card__row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
}

.disk-card__check {
  display: inline-flex;
  align-items: center;
}

.disk-card__name {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.disk-card__meta {
  flex: 1 1 auto;
  min-width: 0;
  text-align: right;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.disk-card__more {
  color: var(--aicss-text-secondary, var(--aicss-text));
  opacity: 0.7;
}

.disk-card__reports {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px;
  border-radius: var(--aicss-radius-sm, 8px);
  background: var(--aicss-surface-2);
}

.disk-card__reports-title {
  font-weight: 600;
  opacity: 0.85;
}

.disk-card__report-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.disk-card__drives {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.disk-card__drives-label {
  opacity: 0.8;
}

.disk-card__drive {
  padding: 3px 10px;
  border: 1px solid var(--aicss-border, var(--aicss-surface-2));
  border-radius: var(--aicss-radius-sm, 8px);
  background: transparent;
  color: inherit;
  font-size: 12px;
  cursor: pointer;
}

.disk-card__drive--active {
  border-color: var(--aicss-accent);
  color: var(--aicss-accent);
}

.disk-card__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 2px;
}

.disk-card__hint,
.disk-card__warn,
.disk-card__empty {
  margin: 0;
  opacity: 0.85;
}

.disk-card__warn {
  color: var(--aicss-warning, var(--aicss-text));
}
</style>
