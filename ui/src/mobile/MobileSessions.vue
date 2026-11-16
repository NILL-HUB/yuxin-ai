<template>
  <div class="m-page">
    <header class="m-page__head">
      <button
        v-if="scopedPlace"
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.sessions.backLocations')"
        @click="backToLocations"
      >
        <icon-left />
      </button>
      <button
        v-else-if="nav === 'drawer'"
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.shell.openNav')"
        @click="openDrawer?.()"
      >
        <icon-menu />
      </button>
      <h1 class="m-page__title">
        {{ t('mobile.sessions.title') }}<span v-if="placeLabel"> · {{ placeLabel }}</span>
      </h1>
      <button
        type="button"
        class="m-sortbtn"
        :aria-label="t('mobile.sessions.sortLabel')"
        @click="toggleSort"
      >
        <icon-swap />
        {{ sortBy === 'updated' ? t('mobile.sessions.sortByUpdated') : t('mobile.sessions.sortByCreated') }}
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
    </header>

    <p v-if="loading" class="m-state">{{ t('mobile.common.loading') }}</p>

    <template v-else>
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
import { computed, inject, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  getConversationPlacements,
  getRecentConversations,
} from '@/shared/services/conversation'
import type { ConversationPlacement } from '@/shared/services/conversation'
import type { RecentConversation } from '@/shared/models/conversation'
import { MOBILE_SHELL_CONTEXT, useMobileShell } from './use-mobile-shell'
import MobilePlacePicker from './MobilePlacePicker.vue'
import {
  DEFAULT_CONVERSATION_NAME,
  displayConversationName,
} from '@/shared/utils/conversation-display'

type SessionItem = RecentConversation & { is_running?: boolean }

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const context = inject(MOBILE_SHELL_CONTEXT, null)
const openDrawer = context?.openDrawer
const { nav } = useMobileShell()

const items = ref<SessionItem[]>([])
const placements = ref<ConversationPlacement[]>([])
const loading = ref(false)
const deviceNames = ref<Record<string, string>>({})
/** 排序字段：默认按更新时间（与 ZCode 手机端默认一致） */
const sortBy = ref<'updated' | 'created'>('updated')

const scopedPlace = computed(() => String(route.query.place || '').trim())

const placeLabel = computed(() => {
  const scope = scopedPlace.value
  if (!scope) return ''
  if (scope === 'cloud') return t('mobile.place.cloud')
  return deviceNames.value[scope] || t('mobile.place.unknownDevice')
})

const placeTag = (deviceId?: string | null) =>
  deviceId ? deviceNames.value[deviceId] || t('mobile.place.unknownDevice') : t('mobile.place.cloud')

const displayName = (item: SessionItem) => {
  const name = item.name === DEFAULT_CONVERSATION_NAME ? '' : item.name
  return name || item.human_message || displayConversationName(item.name, t)
}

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
    } catch {
      placements.value = []
      deviceNames.value = {}
    }
    if (!scopedPlace.value) {
      items.value = []
      return
    }
    const recentResp = await getRecentConversations(50, scopedPlace.value)
    items.value = (recentResp.data || []) as SessionItem[]
  } catch {
    items.value = []
    placements.value = []
  } finally {
    loading.value = false
  }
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

const backToLocations = () => {
  void router.push({ path: '/m/chat' })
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
.m-page {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  padding-bottom: 12px;
}
.m-page__head {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 12px 6px;
  position: sticky;
  top: 0;
  background: var(--aicss-bg);
  z-index: 5;
}
.m-page__title {
  flex: 1;
  min-width: 0;
  font-size: 16px;
  font-weight: 500;
  margin: 0;
  padding-left: 2px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.m-iconbtn {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  color: var(--aicss-text-2);
  width: 34px;
  height: 34px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex: 0 0 auto;
}
.m-iconbtn:hover { background: var(--aicss-surface-2); }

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
  margin: 10px 4px 0;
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

.m-state { padding: 24px 16px; color: var(--aicss-muted); text-align: center; }

/* ---------- 时间分区 ---------- */
.m-group { display: flex; flex-direction: column; }
.m-group__title {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--aicss-muted);
  margin: 0;
  padding: 12px 16px 6px;
}

/* ---------- 会话卡片（对齐 ZCode 手机端） ---------- */
.m-card {
  appearance: none;
  font: inherit;
  text-align: left;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin: 0 12px 8px;
  padding: 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  border-radius: var(--aicss-radius);
  color: var(--aicss-text-2);
  cursor: pointer;
  width: calc(100% - 24px);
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
  color: #2563eb;
  border: 1px solid #93c5fd;
  background: rgba(37, 99, 235, 0.12);
}
.m-badge.is-done {
  color: #fff;
  border: 1px solid transparent;
  background: #22c55e;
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
