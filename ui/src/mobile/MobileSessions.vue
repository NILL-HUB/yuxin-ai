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
        <span class="m-conv__ico" :class="{ 'is-cloud': place === 'cloud' }">
          <icon-message />
        </span>
        <span class="m-conv__main">
          <span class="m-conv__title">{{ displayName(item) }}</span>
          <span class="m-conv__sub">{{ item.ai_message }}</span>
        </span>
        <span class="m-conv__time">{{ formatTime(item.latest_message_at) }}</span>
      </button>

      <div v-if="!items.length" class="m-empty">
        <icon-message class="m-empty__icon" />
        <p class="m-empty__title">{{ t('mobile.sessions.empty') }}</p>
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
 * 移动端会话列表：**只显示当前位置（云端或某台设备）的会话**。
 *
 * 位置由 `useMobileShell().place` 单一权威控制（与「我的 → 会话」板块同源）；
 * 数据走 `/conversations/recent?device_id=<cloud|设备id>`，与位置聚合计数口径一致。
 */
import { computed, inject, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { getConversationPlacements, getRecentConversations } from '@/services/conversation'
import { MOBILE_SHELL_CONTEXT, useMobileShell } from './use-mobile-shell'

type RecentConversation = {
  id: string
  name: string
  human_message: string
  ai_message: string
  latest_message_at: number
}

const { t } = useI18n()
const router = useRouter()
const context = inject(MOBILE_SHELL_CONTEXT, null)
const openDrawer = context?.openDrawer
const { nav, place } = useMobileShell()

const items = ref<RecentConversation[]>([])
const loading = ref(false)
const placeLabel = ref('')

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
    // 位置名：云端固定文案；设备名从位置聚合里取（设备已移除则回落「未知设备」）
    if (place.value === 'cloud') {
      placeLabel.value = t('mobile.place.cloud')
    } else {
      try {
        const resp = await getConversationPlacements()
        const hit = (resp.data || []).find((p) => p.device_id === place.value)
        placeLabel.value = hit?.name || t('mobile.place.unknownDevice')
      } catch {
        placeLabel.value = t('mobile.place.unknownDevice')
      }
    }
    const resp = await getRecentConversations(50, place.value)
    items.value = (resp.data || []) as RecentConversation[]
  } catch {
    items.value = []
  } finally {
    loading.value = false
  }
}

const openConversation = (item: RecentConversation) => {
  // 过渡：消息流复用桌面 HomeView（响应式部分适配）；移动端专属消息流见落地计划阶段 3+
  void router.push({ path: '/home', query: { conversation_id: item.id } })
}

const startNew = () => {
  void router.push({ path: '/home', query: { new: '1' } })
}

onMounted(load)
watch(place, load)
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

.m-state {
  padding: 24px 16px;
  color: var(--aicss-muted);
  text-align: center;
}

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
.m-conv__title {
  color: var(--aicss-text);
  font-size: 14px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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
.m-empty__hint { font-size: 12px; margin: 0; }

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
