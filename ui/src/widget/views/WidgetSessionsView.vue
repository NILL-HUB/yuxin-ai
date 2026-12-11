<template>
  <div class="ws">
    <div class="ws-tools">
      <input
        v-model="keyword"
        class="ws-search"
        :placeholder="t('widget.sessions.search')"
        @keyup.esc="keyword = ''"
      />
      <button type="button" class="ws-new" @click="emit('new')">
        ＋ {{ t('widget.chat.newChat') }}
      </button>
    </div>

    <div class="ws-list">
      <p v-if="loading" class="ws-state">{{ t('mobile.common.loading') }}</p>
      <template v-else>
        <section v-for="group in groups" :key="group.key" class="ws-group">
          <div class="ws-group-title">
            {{ group.label }}
            <span class="ws-group-count">{{ group.items.length }}</span>
            <span v-if="group.offline" class="ws-offline">{{ t('widget.sessions.offline') }}</span>
          </div>
          <div
            v-for="item in group.items"
            :key="item.id"
            class="ws-row"
            :class="{ 'is-active': item.id === activeId }"
            @click="renamingId ? undefined : emit('open', item)"
          >
            <span class="ws-ic" :class="{ 'is-device': Boolean(item.desktop_device_id) }" />
            <span v-if="renamingId === item.id" class="ws-rename" @click.stop>
              <input
                v-model="renameDraft"
                class="ws-rename-input"
                maxlength="120"
                @keyup.enter="confirmRename(item)"
                @keyup.esc="cancelRename"
              />
              <button type="button" class="ws-rename-btn" @click="confirmRename(item)">✓</button>
              <button type="button" class="ws-rename-btn" @click="cancelRename">✕</button>
            </span>
            <span v-else class="ws-main">
              <span class="ws-name">{{ displayName(item) }}</span>
              <span class="ws-meta">{{ placeLabel(item) }} · {{ relativeTime(item.latest_message_at) }}</span>
            </span>
            <span v-if="item.is_running" class="ws-badge run">{{ t('mobile.chat.statusRunning') }}</span>
            <span v-else class="ws-badge done">✓</span>
            <a-dropdown position="br" trigger="click">
              <button type="button" class="ws-more" @click.stop>⋯</button>
              <template #content>
                <a-doption @click="startRename(item)">{{ t('widget.sessions.rename') }}</a-doption>
                <a-doption @click="remove(item)">{{ t('widget.sessions.remove') }}</a-doption>
                <a-doption @click="emit('fullPanel')">{{ t('widget.sessions.manageInFull') }}</a-doption>
              </template>
            </a-dropdown>
          </div>
        </section>

        <p v-if="!groups.length" class="ws-empty">
          {{ keyword ? t('widget.chat.historyFailed') : t('widget.sessions.empty') }}
        </p>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 组件 · 会话视图：按执行位置分组 + 搜索 + 切换/重命名/删除。
 * 点击会话只 emit 给壳（壳切到对话视图并加载），不跳完整面板。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Modal, Message } from '@arco-design/web-vue'

import {
  deleteConversation,
  getConversationPlacements,
  getRecentConversations,
  updateConversationName,
} from '@/shared/services/conversation'
import type { ConversationPlacement } from '@/shared/services/conversation'
import type { RecentConversation } from '@/shared/models/conversation'
import { resolveSessionDisplayName } from '@/shared/utils/conversation-display'

type SessionItem = RecentConversation & { is_running?: boolean }

const props = withDefaults(defineProps<{ activeId?: string; visible?: boolean }>(), {
  activeId: '',
  visible: true,
})
const emit = defineEmits<{
  (event: 'open', item: SessionItem): void
  (event: 'new'): void
  (event: 'fullPanel'): void
  (event: 'renamed'): void
}>()

const { t } = useI18n()

const loading = ref(false)
const keyword = ref('')
const items = ref<SessionItem[]>([])
const placements = ref<ConversationPlacement[]>([])

const deviceName = (id: string | null | undefined) => {
  if (!id) return t('widget.sessions.cloud')
  const placement = placements.value.find((p) => p.device_id === id)
  return placement?.name || t('mobile.place.unknownDevice')
}

/**
 * 在线态只读位置聚合（服务端按物理机器身份归并后的唯一权威），
 * 不再自己拿设备列表按 device_id 比对——旧 device_id 被解绑、机器以新身份
 * 在线时，自行判定会把整组会话误标「离线」（2026-12-03 实测）。
 */
const deviceOnline = (id: string | null | undefined) => {
  if (!id) return true
  const placement = placements.value.find((p) => p.device_id === id)
  return Boolean(placement?.online)
}

const placeLabel = (item: SessionItem) => deviceName(item.desktop_device_id)

const displayName = (item: SessionItem) => resolveSessionDisplayName(item, t)

const relativeTime = (ts?: number | null) => {
  if (!ts) return ''
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - ts)
  if (diff < 60) return `${diff} 秒`
  if (diff < 3600) return `${Math.floor(diff / 60)} 分`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时`
  return `${Math.floor(diff / 86400)} 天`
}

const filtered = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return items.value
  return items.value.filter((item) => {
    const text = `${item.name || ''} ${item.human_message || ''}`.toLowerCase()
    return text.includes(kw)
  })
})

const groups = computed(() => {
  const cloud = filtered.value.filter((item) => !item.desktop_device_id)
  const byDevice = new Map<string, SessionItem[]>()
  for (const item of filtered.value) {
    if (!item.desktop_device_id) continue
    const key = String(item.desktop_device_id)
    const list = byDevice.get(key) || []
    list.push(item)
    byDevice.set(key, list)
  }
  const result = [
    {
      key: 'cloud',
      label: t('widget.sessions.cloud'),
      offline: false,
      items: cloud,
    },
  ]
  for (const [deviceId, list] of byDevice) {
    result.push({
      key: deviceId,
      label: deviceName(deviceId),
      offline: !deviceOnline(deviceId),
      items: list,
    })
  }
  return result.filter((group) => group.items.length)
})

// 快速切换 tab 会反复触发 load（每次 2-3 个接口）：8s 内复用上次结果，
// 操作后的显式刷新用 force: true，避免切页瞬间形成请求风暴。
const LOAD_THROTTLE_MS = 8000
let lastLoadedAt = 0
const load = async (options: { force?: boolean } = {}) => {
  const now = Date.now()
  if (!options.force && now - lastLoadedAt < LOAD_THROTTLE_MS) return
  lastLoadedAt = now
  loading.value = true
  try {
    // 位置聚合已含 online（同机归并后的权威态），不再额外拉设备列表自行判定。
    const [recent, placement] = await Promise.all([
      getRecentConversations(80).catch(() => ({ data: [] })),
      getConversationPlacements().catch(() => ({ data: [] })),
    ])
    items.value = (recent.data || []) as SessionItem[]
    placements.value = (placement.data || []) as ConversationPlacement[]
  } finally {
    loading.value = false
  }
}

const renamingId = ref('')
const renameDraft = ref('')

const startRename = (item: SessionItem) => {
  renamingId.value = item.id
  renameDraft.value = displayName(item)
}

const cancelRename = () => {
  renamingId.value = ''
  renameDraft.value = ''
}

const confirmRename = async (item: SessionItem) => {
  const next = renameDraft.value.trim()
  if (!next) return
  try {
    await updateConversationName(item.id, next)
    cancelRename()
    await load({ force: true })
    emit('renamed')
  } catch {
    Message.error(t('widget.chat.failed'))
  }
}

const remove = (item: SessionItem) => {
  Modal.warning({
    title: t('widget.sessions.remove'),
    content: t('widget.sessions.removeConfirm'),
    hideCancel: false,
    okText: t('widget.sessions.remove'),
    cancelText: t('common.actions.cancel'),
    onOk: async () => {
      try {
        await deleteConversation(item.id)
        await load({ force: true })
        emit('renamed')
      } catch {
        Message.error(t('widget.chat.failed'))
      }
    },
  })
}

watch(
  () => props.visible,
  (visible) => {
    if (visible) void load()
  },
)

onMounted(() => void load({ force: true }))

// 供父级（WidgetShell）在「刚发出新消息/新建会话」后主动刷新列表：
// 否则本视图只在 onMounted 拉一次，新会话在列表里看不到（2026-11-22 实测）。
defineExpose({ refresh: () => load({ force: true }) })
</script>

<style scoped>
.ws {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.ws-tools {
  flex: 0 0 auto;
  padding: 12px 12px 6px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ws-search {
  height: 36px;
  border-radius: 10px;
  border: 1px solid var(--aicss-border);
  background: color-mix(in srgb, var(--aicss-surface-2) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-text);
  padding: 0 12px;
  font: inherit;
  font-size: 12px;
  outline: none;
}
.ws-search:focus {
  border-color: var(--aicss-accent);
}
.ws-new {
  height: 34px;
  border-radius: 10px;
  border: 1px dashed var(--aicss-border-strong);
  background: transparent;
  color: var(--aicss-accent-text);
  font: inherit;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.ws-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 4px 10px 12px;
}
.ws-group {
  margin-bottom: 8px;
}
.ws-group-title {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 4px 4px;
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.04em;
  color: var(--aicss-subtle);
  text-transform: uppercase;
}
.ws-group-count {
  font-weight: 500;
  color: var(--aicss-subtle);
}
.ws-offline {
  margin-left: auto;
  font-size: 9.5px;
  font-weight: 700;
  color: var(--aicss-warning);
  background: color-mix(in srgb, var(--aicss-warning-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
  padding: 2px 7px;
  border-radius: 999px;
  text-transform: none;
}
.ws-row {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 9px 8px;
  border-radius: 11px;
  cursor: pointer;
}
.ws-row:hover {
  background: color-mix(in srgb, var(--aicss-surface-2) calc(100% * var(--wv-bg-fill, 1)), transparent);
}
.ws-row.is-active {
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
}
.ws-ic {
  width: 26px;
  height: 26px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
  flex: 0 0 auto;
}
.ws-ic.is-device {
  background: color-mix(in srgb, var(--aicss-warning) 16%, transparent);
}
.ws-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.ws-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--aicss-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ws-meta {
  font-size: 10.5px;
  color: var(--aicss-subtle);
}
.ws-badge {
  flex: 0 0 auto;
  font-size: 9px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 999px;
}
.ws-badge.run {
  color: #2d6bff;
  background: rgba(45, 107, 255, 0.1);
}
.ws-badge.done {
  color: var(--aicss-success);
  background: var(--aicss-success-soft);
}
.ws-more {
  border: 0;
  background: transparent;
  color: var(--aicss-subtle);
  font-size: 14px;
  cursor: pointer;
  padding: 2px 4px;
  flex: 0 0 auto;
}
.ws-rename {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
}
.ws-rename-input {
  flex: 1;
  min-width: 0;
  height: 30px;
  border-radius: 8px;
  border: 1px solid var(--aicss-accent);
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-text);
  padding: 0 10px;
  font: inherit;
  font-size: 12px;
  outline: none;
}
.ws-rename-btn {
  width: 26px;
  height: 26px;
  border-radius: 7px;
  border: 1px solid var(--aicss-border);
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-text-2);
  cursor: pointer;
  flex: 0 0 auto;
}
.ws-state,
.ws-empty {
  margin: 16px 0;
  text-align: center;
  font-size: 11.5px;
  color: var(--aicss-muted);
}
</style>
