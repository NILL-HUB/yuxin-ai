<template>
  <div class="m-page">
    <MobileTopBar :title="headTitle" back-to="/m/home">
      <template #right>
        <button
          type="button"
          class="m-sortbtn"
          :aria-label="t('mobile.sessions.sortLabel')"
          @click="toggleSort"
        >
          <icon-swap />
          <span v-if="!scopedPlace">{{
            sortBy === 'updated' ? t('mobile.sessions.sortByUpdated') : t('mobile.sessions.sortByCreated')
          }}</span>
        </button>
        <button type="button" class="m-iconbtn" :aria-label="t('mobile.common.refresh')" @click="load">
          <icon-refresh />
        </button>
        <button
          v-if="scopedPlace"
          type="button"
          class="m-managebtn"
          @click="openManage"
        >
          {{ t('mobile.sessions.manage') }}
        </button>
        <!-- 新建会话：先选执行环境（云端 / 某台设备）再进入新会话 -->
        <button
          type="button"
          class="m-iconbtn"
          :aria-label="t('mobile.sessions.newChat')"
          @click="pickerVisible = true"
        >
          <icon-plus />
        </button>
      </template>
    </MobileTopBar>

    <p v-if="loading" class="m-state">{{ t('mobile.common.loading') }}</p>

    <template v-else>
      <!-- 定时任务：按任务聚合（点任务看运行记录），入口保留在会话记录页 -->
      <section v-if="!scopedPlace && scheduleGroups.length" class="m-group">
        <h2 class="m-group__title">{{ t('mobile.schedules.title') }}</h2>
        <button
          v-for="group in scheduleGroups"
          :key="group.schedule_task_id"
          type="button"
          class="m-card m-card--schedule"
          @click="openScheduleGroup(group)"
        >
          <span class="m-card__main">
            <span class="m-card__title">{{ group.task_name }}</span>
            <span class="m-card__meta">
              {{ t('mobile.schedules.runCount', { count: group.run_count }) }}
              <template v-if="group.last_run_at"> · {{ t('mobile.schedules.latest', { time: relativeTime(group.last_run_at) }) }}</template>
            </span>
          </span>
          <span v-if="!group.enabled" class="m-badge m-badge--muted">{{ t('mobile.schedules.disabled') }}</span>
          <icon-right v-else class="m-card__chev" />
        </button>
      </section>

      <!-- 未选位置：按执行位置聚合（云端 / 各设备） -->
      <section v-if="!scopedPlace" class="m-group">
        <h2 class="m-group__title">{{ t('mobile.sessions.locationsTitle') }}</h2>
        <button
          v-for="place in placements"
          :key="`${place.type}:${place.device_id || ''}`"
          type="button"
          class="m-card"
          @click="openPlace(place)"
        >
          <span class="m-card__main">
            <span class="m-card__title">
              {{ place.type === 'cloud' ? t('mobile.place.cloud') : place.name || t('mobile.place.unknownDevice') }}
            </span>
            <span class="m-card__meta">
              {{ t('mobile.sessions.count', { count: place.count }) }}
            </span>
          </span>
          <icon-right class="m-card__chev" />
        </button>
        <p class="m-page__hint">{{ t('mobile.sessions.locationsHint') }}</p>
        <div v-if="!placements.length" class="m-empty">
          <icon-message class="m-empty__icon" />
          <p class="m-empty__title">{{ t('mobile.sessions.emptyAll') }}</p>
          <p class="m-empty__hint">{{ t('mobile.sessions.emptyHint') }}</p>
        </div>
      </section>

      <!-- 已选位置：时间分区（今天 / 昨天 / 本周 / 更早） -->
      <template v-else>
        <div v-if="scopedDeviceNotice" class="m-device-notice">
          <icon-exclamation-circle class="m-device-notice__icon" />
          <span>
            {{
              scopedDeviceNotice === 'offline'
                ? t('mobile.sessions.deviceOfflineHint', { name: placeLabel })
                : t('mobile.sessions.deviceRemovedHint')
            }}
          </span>
        </div>
        <section v-for="group in groups" :key="group.key" class="m-group">
          <h2 class="m-group__title">{{ group.label }}</h2>
          <button
            v-for="item in group.items"
            :key="item.id"
            type="button"
            class="m-card"
            @click="openConversation(item)"
          >
            <span class="m-card__main">
              <span class="m-card__title">{{ displayName(item) }}</span>
              <span class="m-card__meta">
                {{ placeTag(item.desktop_device_id) }} · {{ relativeTime(sortTs(item)) }}
              </span>
            </span>
            <span class="m-badge" :class="item.is_running ? 'is-running' : 'is-done'">
              <span v-if="item.is_running" class="m-badge__spinner" aria-hidden="true" />
              <icon-check v-else class="m-badge__icon" aria-hidden="true" />
              {{ item.is_running ? t('mobile.sessions.statusRunning') : t('mobile.sessions.statusDone') }}
            </span>
          </button>
        </section>

        <div v-if="!groups.length" class="m-empty">
          <icon-message class="m-empty__icon" />
          <p class="m-empty__title">{{ t('mobile.sessions.empty') }}</p>
          <p class="m-empty__hint">{{ t('mobile.sessions.emptyHint') }}</p>
        </div>
      </template>
    </template>

    <MobilePlacePicker v-model:visible="pickerVisible" @select="onPickPlace" />
    <MobileScheduleGroupSheet
      v-model:visible="scheduleSheetVisible"
      :group="activeScheduleGroup"
      @open="openScheduleRun"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端会话列表（对话标签主界面）。
 *
 * 形态对齐 ZCode 手机端：**时间分区**（今天/昨天/本周/更早）+ 卡片
 * （标题 + 「位置 · 相对时间」+ 右侧状态徽标）。
 * 差异点：我们的排列**跨设备与云端**，位置在副标题里区分；支持
 * **按更新时间（默认）/ 创建时间** 切换排序。
 *
 * 数据：`/conversations/recent`（带 `is_running` 与 `desktop_device_id`）；
 * `?place=cloud|<device_id>` 时只看该位置（「我的 → 会话」入口）。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  getConversationPlacements,
  getRecentConversations,
  getScheduleGroups,
} from '@/shared/services/conversation'
import type { ConversationPlacement } from '@/shared/services/conversation'
import type { RecentConversation, ScheduleGroup } from '@/shared/models/conversation'
import MobileTopBar from './components/MobileTopBar.vue'
import MobilePlacePicker from './MobilePlacePicker.vue'
import MobileScheduleGroupSheet from './MobileScheduleGroupSheet.vue'
import { resolveSessionDisplayName } from '@/shared/utils/conversation-display'

type SessionItem = RecentConversation & { is_running?: boolean }

const { t } = useI18n()
const route = useRoute()
const router = useRouter()

const items = ref<SessionItem[]>([])
const placements = ref<ConversationPlacement[]>([])
const scheduleGroups = ref<ScheduleGroup[]>([])
const scheduleSheetVisible = ref(false)
const activeScheduleGroup = ref<ScheduleGroup | null>(null)
const loading = ref(false)
const deviceNames = ref<Record<string, string>>({})
/** device_id -> 该位置当前是否可执行（服务端按机器身份归并后的唯一权威） */
const deviceOnline = ref<Record<string, boolean>>({})
/**
 * 设备位置提示：offline=设备离线（历史会话仍可看，但不能在它上面继续干活）；
 * removed=设备已解绑（历史会话仍在）。空串=无提示。
 *
 * 在线态只读 `/conversations/placements` 的 `online`（后端按物理机器身份归并，
 * 换安装形态/重装后旧 device_id 仍能正确判在线）；前端不再拿设备列表按
 * device_id 自行比对——那会把「机器以新身份在线、会话绑旧 id」误判成离线。
 */
const scopedDeviceNotice = ref<'' | 'offline' | 'removed'>('')
/** 排序字段：默认按更新时间（与 ZCode 手机端默认一致） */
const sortBy = ref<'updated' | 'created'>('updated')

const scopedPlace = computed(() => String(route.query.place || '').trim())
/** 当前位置若是设备则返回 device_id，云端/未选位置返回空串。 */
const scopedDeviceId = computed(() => {
  const scope = scopedPlace.value
  return scope && scope !== 'cloud' ? scope : ''
})

const headTitle = computed(() =>
  placeLabel.value
    ? `${t('mobile.sessions.title')} · ${placeLabel.value}`
    : t('mobile.sessions.title'),
)

const placeLabel = computed(() => {
  const scope = scopedPlace.value
  if (!scope) return ''
  if (scope === 'cloud') return t('mobile.place.cloud')
  return deviceNames.value[scope] || t('mobile.place.unknownDevice')
})

const placeTag = (deviceId?: string | null) =>
  deviceId ? deviceNames.value[deviceId] || t('mobile.place.unknownDevice') : t('mobile.place.cloud')

const displayName = (item: SessionItem) => resolveSessionDisplayName(item, t)

/** 当前排序字段对应的时间戳（秒）。 */
const sortTs = (item: SessionItem) =>
  sortBy.value === 'updated' ? item.latest_message_at : item.created_at

/** 相对时间：刚刚 / N分 / N小时 / N天（对齐 ZCode 手机端的副标题）。 */
const relativeTime = (ts: number) => {
  if (!ts) return ''
  const diffMs = Date.now() - ts * 1000
  const minutes = Math.floor(diffMs / 60000)
  if (minutes < 1) return t('mobile.time.justNow')
  if (minutes < 60) return t('mobile.time.minutes', { n: minutes })
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return t('mobile.time.hours', { n: hours })
  return t('mobile.time.days', { n: Math.floor(hours / 24) })
}

/** 时间分区：今天 / 昨天 / 本周（7 天内）/ 更早。 */
const groups = computed(() => {
  const list = items.value.slice().sort((a, b) => sortTs(b) - sortTs(a))
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const dayMs = 86400000
  const buckets: Record<string, SessionItem[]> = { today: [], yesterday: [], thisWeek: [], earlier: [] }
  for (const item of list) {
    const ts = sortTs(item) * 1000
    if (ts >= startOfToday) buckets.today.push(item)
    else if (ts >= startOfToday - dayMs) buckets.yesterday.push(item)
    else if (ts >= startOfToday - dayMs * 7) buckets.thisWeek.push(item)
    else buckets.earlier.push(item)
  }
  return [
    { key: 'today', label: t('mobile.time.today'), items: buckets.today },
    { key: 'yesterday', label: t('mobile.time.yesterday'), items: buckets.yesterday },
    { key: 'thisWeek', label: t('mobile.time.thisWeek'), items: buckets.thisWeek },
    { key: 'earlier', label: t('mobile.time.earlier'), items: buckets.earlier },
  ].filter((g) => g.items.length)
})

const toggleSort = () => {
  sortBy.value = sortBy.value === 'updated' ? 'created' : 'updated'
}

const load = async () => {
  loading.value = true
  try {
    try {
      const placementResp = await getConversationPlacements()
      placements.value = (placementResp.data || []) as ConversationPlacement[]
      deviceNames.value = Object.fromEntries(
        placements.value
          .filter((p) => p.type === 'device' && p.device_id)
          .map((p) => [String(p.device_id), p.name || '']),
      )
      deviceOnline.value = Object.fromEntries(
        placements.value
          .filter((p) => p.type === 'device' && p.device_id)
          .map((p) => [String(p.device_id), Boolean(p.online)]),
      )
    } catch {
      placements.value = []
      deviceNames.value = {}
    }
    if (!scopedPlace.value) {
      items.value = []
      try {
        const scheduleResp = await getScheduleGroups(20)
        scheduleGroups.value = (scheduleResp.data || []) as ScheduleGroup[]
      } catch {
        scheduleGroups.value = []
      }
      return
    }
    scheduleGroups.value = []
    const recentResp = await getRecentConversations(50, scopedPlace.value)
    items.value = (recentResp.data || []) as SessionItem[]
    void loadScopedDeviceNotice()
  } catch {
    items.value = []
    placements.value = []
  } finally {
    loading.value = false
  }
}

/** 探测当前设备位置的可执行状态（只读位置聚合的 online，不再拉设备列表自行比对）。 */
const loadScopedDeviceNotice = async () => {
  scopedDeviceNotice.value = ''
  if (!scopedDeviceId.value) return
  const placement = placements.value.find(
    (p) => p.type === 'device' && p.device_id === scopedDeviceId.value,
  )
  if (!placement) {
    scopedDeviceNotice.value = 'removed'
    return
  }
  scopedDeviceNotice.value = placement.online ? '' : 'offline'
}

const openConversation = (item: SessionItem) => {
  // 带上执行位置：会话页据此展示「在 XX 上执行」，也让后续请求保持绑定
  void router.push({
    path: `/m/session/${item.id}`,
    query: item.desktop_device_id ? { device_id: item.desktop_device_id } : {},
  })
}

const openPlace = (place: ConversationPlacement) => {
  void router.push({
    path: '/m/chat',
    query: {
      place: place.type === 'cloud' ? 'cloud' : String(place.device_id || ''),
    },
  })
}

const openScheduleGroup = (group: ScheduleGroup) => {
  activeScheduleGroup.value = group
  scheduleSheetVisible.value = true
}

const openScheduleRun = (conversationId: string) => {
  void router.push({ path: `/m/session/${conversationId}` })
}

const openManage = () => {
  void router.push({
    path: '/m/sessions/manage',
    query: scopedPlace.value ? { place: scopedPlace.value } : {},
  })
}

const pickerVisible = ref(false)

/** 选好执行环境后进入新会话（云端 = 不绑设备；设备 = 绑定该设备）。 */
const onPickPlace = (payload: { type: 'cloud' | 'device'; deviceId: string }) => {
  void router.push({
    path: '/m/session/new',
    query: payload.type === 'cloud' ? {} : { device_id: payload.deviceId },
  })
}

onMounted(load)
watch(() => route.query.place, load)
</script>

<style scoped>

/* 设备位置提示条：离线/已解绑时说明「历史仍可看、但不能在设备上继续执行」 */
.m-device-notice {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 10px 14px 0;
  padding: 10px 12px;
  border-radius: var(--aicss-radius-sm);
  border: 1px solid color-mix(in srgb, var(--aicss-warning) 45%, transparent);
  background: var(--aicss-warning-soft);
  color: var(--aicss-text);
  font-size: 12px;
  line-height: 1.55;
}
.m-device-notice__icon {
  color: var(--aicss-warning);
  font-size: 14px;
  flex: 0 0 auto;
  margin-top: 1px;
}

/* 管理入口（位置视图） */
.m-managebtn {
  appearance: none;
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  color: var(--aicss-accent-text);
  border: 0;
  background: transparent;
  padding: 6px 4px;
  cursor: pointer;
  flex: 0 0 auto;
}
.m-page__hint {
  margin: 10px 14px 0;
  font-size: 11px;
  line-height: 1.55;
  color: var(--aicss-subtle);
}

/* 排序切换（显示当前排序字段，点击切换） */
.m-sortbtn {
  appearance: none;
  font: inherit;
  font-size: 11.5px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 1px solid var(--aicss-border-strong);
  background: var(--aicss-surface-2);
  color: var(--aicss-text-2);
  border-radius: 999px;
  padding: 4px 10px;
  cursor: pointer;
  flex: 0 0 auto;
  white-space: nowrap;
}


/* ---------- 时间分区 ---------- */
.m-group { display: flex; flex-direction: column; }
.m-group__title {
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.02em;
  color: var(--aicss-muted);
  margin: 0;
  padding: 14px 14px 6px;
}

/* ---------- 会话卡片（对齐 ZCode 手机端） ---------- */
.m-card {
  appearance: none;
  font: inherit;
  text-align: left;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin: 0 14px 8px;
  padding: 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  border-radius: var(--aicss-radius);
  color: var(--aicss-text-2);
  cursor: pointer;
  width: calc(100% - 28px);
}
.m-card__main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 4px; }
.m-card__title {
  color: var(--aicss-text);
  font-size: 14.5px;
  line-height: 1.4;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.m-card__meta {
  font-size: 12px;
  color: var(--aicss-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ---------- 状态徽标 ---------- */
.m-badge {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  padding: 3px 10px;
  border-radius: 999px;
  white-space: nowrap;
  margin-top: 2px;
}
.m-badge.is-running {
  color: var(--aicss-accent-text);
  border: 1px solid var(--aicss-accent);
  background: var(--aicss-accent-soft);
}
.m-badge.is-done {
  color: var(--color-white);
  border: 1px solid transparent;
  background: var(--aicss-success);
}
.m-badge__icon { font-size: 12px; }
.m-badge--muted {
  color: var(--aicss-muted);
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
}
.m-card__chev { color: var(--aicss-subtle); flex: 0 0 auto; align-self: center; }
.m-badge__spinner {
  width: 10px;
  height: 10px;
  border-radius: 999px;
  border: 1.5px solid currentColor;
  border-top-color: transparent;
  animation: m-spin 0.9s linear infinite;
}
@keyframes m-spin {
  to { transform: rotate(360deg); }
}
@media (prefers-reduced-motion: reduce) {
  .m-badge__spinner { animation-duration: 3s; }
}

.m-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 40px 24px 28px;
  text-align: center;
  color: var(--aicss-muted);
}
.m-empty__icon { font-size: 30px; color: var(--aicss-subtle); }
.m-empty__title { color: var(--aicss-text); margin: 6px 0 0; }
.m-empty__hint { font-size: 12px; margin: 0; line-height: 1.6; }

</style>
