<template>
  <div class="m-page">
    <header class="m-page__head">
      <button
        v-if="nav === 'drawer'"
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
      <button type="button" class="m-iconbtn" :aria-label="t('mobile.common.refresh')" @click="load">
        <icon-refresh />
      </button>
    </header>

    <p v-if="loading" class="m-state">{{ t('mobile.common.loading') }}</p>

    <template v-else>
      <button
        v-for="item in items"
        :key="item.id"
        type="button"
        class="m-conv"
        @click="openConversation(item)"
      >
        <span class="m-conv__ico" :class="{ 'is-cloud': !item.desktop_device_id }">
          <icon-message />
        </span>
        <span class="m-conv__main">
          <span class="m-conv__title-row">
            <span class="m-conv__title">{{ displayName(item) }}</span>
            <!-- 执行位置标识：云端 / 设备名（与「我的」板块的命名同源） -->
            <span class="m-conv__place" :class="{ 'is-cloud': !item.desktop_device_id }">
              {{ placeTag(item.desktop_device_id) }}
            </span>
          </span>
          <span class="m-conv__sub">{{ item.ai_message }}</span>
        </span>
        <span class="m-conv__time">{{ formatTime(item.latest_message_at) }}</span>
      </button>

      <div v-if="!items.length" class="m-empty">
        <icon-message class="m-empty__icon" />
        <p class="m-empty__title">
          {{ scopedPlace ? t('mobile.sessions.empty') : t('mobile.sessions.emptyAll') }}
        </p>
        <p class="m-empty__hint">{{ t('mobile.sessions.emptyHint') }}</p>
      </div>

      <button type="button" class="m-cta" @click="startNew">
        <icon-plus />
        {{ t('mobile.sessions.newHere', { place: placeLabel || t('mobile.place.cloud') }) }}
      </button>
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端会话列表（对话标签的主界面）。
 *
 * - 默认（无 `?place=`）：**云端与所有设备的会话统一排列**，每条带位置标识，
 *   按时间（最新消息）倒序——与 ZCode 手机端的会话排列一致，只是我们的
 *   排列跨设备/云端；
 * - `?place=cloud|<device_id>`：只看该位置（「我的 → 会话」板块入口），
 *   与默认列表共用同一组件与排序，避免两套列表。
 *
 * 位置标识的名称来自 `/conversations/placements`（与「我的」板块同源）。
 */
import { computed, inject, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getConversationPlacements, getRecentConversations } from '@/services/conversation'
import type { RecentConversation } from '@/models/conversation'
import { MOBILE_SHELL_CONTEXT, useMobileShell } from './use-mobile-shell'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const context = inject(MOBILE_SHELL_CONTEXT, null)
const openDrawer = context?.openDrawer
const { nav } = useMobileShell()

const items = ref<RecentConversation[]>([])
const loading = ref(false)
const deviceNames = ref<Record<string, string>>({})

/** `?place=` 指定时的位置过滤；不指定 = 全部混排。 */
const scopedPlace = computed(() => String(route.query.place || '').trim())

const placeLabel = computed(() => {
  const scope = scopedPlace.value
  if (!scope) return ''
  if (scope === 'cloud') return t('mobile.place.cloud')
  return deviceNames.value[scope] || t('mobile.place.unknownDevice')
})

/** 每条会话的位置标识文案。 */
const placeTag = (deviceId?: string | null) =>
  deviceId ? deviceNames.value[deviceId] || t('mobile.place.unknownDevice') : t('mobile.place.cloud')

const displayName = (item: RecentConversation) =>
  item.name || item.human_message || t('mobile.sessions.untitled')

const formatTime = (ts: number) => {
  if (!ts) return ''
  const date = new Date(ts * 1000)
  const now = new Date()
  const sameDay = date.toDateString() === now.toDateString()
  if (sameDay) {
    return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
  }
  return `${date.getMonth() + 1}-${String(date.getDate()).padStart(2, '0')}`
}

const load = async () => {
  loading.value = true
  try {
    try {
      const placementResp = await getConversationPlacements()
      deviceNames.value = Object.fromEntries(
        (placementResp.data || [])
          .filter((p) => p.type === 'device' && p.device_id)
          .map((p) => [String(p.device_id), p.name || '']),
      )
    } catch {
      deviceNames.value = {}
    }
    const resp = await getRecentConversations(50, scopedPlace.value || undefined)
    items.value = resp.data || []
  } catch {
    items.value = []
  } finally {
    loading.value = false
  }
}

const openConversation = (item: RecentConversation) => {
  void router.push({ path: `/m/session/${item.id}` })
}

const startNew = () => {
  // 新会话：进入对应位置的空白消息流（云端 = 不绑设备）
  void router.push({
    path: '/m/session/new',
    query: scopedPlace.value ? { device_id: scopedPlace.value } : {},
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
  gap: 8px;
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

.m-state { padding: 24px 16px; color: var(--aicss-muted); text-align: center; }

.m-conv {
  appearance: none;
  font: inherit;
  text-align: left;
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0 12px 8px;
  padding: 11px 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  border-radius: var(--aicss-radius);
  color: var(--aicss-text-2);
  cursor: pointer;
}
.m-conv__ico {
  width: 34px;
  height: 34px;
  border-radius: 999px;
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--aicss-surface-2);
  border: 1px solid var(--aicss-border);
  color: var(--aicss-text-2);
}
.m-conv__ico.is-cloud {
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
  border-color: transparent;
}
.m-conv__main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.m-conv__title-row { display: flex; align-items: center; gap: 6px; min-width: 0; }
.m-conv__title {
  color: var(--aicss-text);
  font-size: 14px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.m-conv__place {
  flex: 0 0 auto;
  font-size: 10.5px;
  line-height: 1.6;
  padding: 0 7px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border-strong);
  color: var(--aicss-muted);
  background: var(--aicss-surface-2);
  max-width: 96px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.m-conv__place.is-cloud {
  color: var(--aicss-accent-text);
  background: var(--aicss-accent-soft);
  border-color: transparent;
}
.m-conv__sub {
  font-size: 11.5px;
  color: var(--aicss-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.m-conv__time { font-size: 11px; color: var(--aicss-subtle); flex: 0 0 auto; }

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

.m-cta {
  appearance: none;
  font: inherit;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  margin: 4px 12px 0;
  padding: 11px;
  border: 1px dashed var(--aicss-border-strong);
  border-radius: var(--aicss-radius);
  background: var(--aicss-surface);
  color: var(--aicss-accent-text);
  cursor: pointer;
  font-size: 13.5px;
}
</style>
