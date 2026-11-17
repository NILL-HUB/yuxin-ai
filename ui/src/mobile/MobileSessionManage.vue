<template>
  <div class="m-page">
    <MobileTopBar :title="placeLabel || t('mobile.sessionManage.title')" back-to="/m/chat">
      <template #right>
        <button type="button" class="ms__toggle" @click="toggleAll">
          {{ allSelected ? t('mobile.sessionManage.clearAll') : t('mobile.sessionManage.selectAll') }}
        </button>
      </template>
    </MobileTopBar>

    <p class="m-note">{{ t('mobile.sessionManage.hint') }}</p>

    <p v-if="loading" class="m-state">{{ t('mobile.common.loading') }}</p>
    <div v-else class="ms__list">
      <section v-for="group in groups" :key="group.key" class="m2-section">
        <div class="m2-section__head">
          <span class="m2-section__title">{{ group.label }}</span>
        </div>
        <div class="m2-card">
          <div v-for="item in group.items" :key="item.id" class="m2-row">
            <button
              type="button"
              class="ms__check"
              :class="{ 'is-on': selected.has(item.id) }"
              :aria-label="t('mobile.sessionManage.selectOne')"
              @click="toggle(item.id)"
            >
              <icon-check v-if="selected.has(item.id)" />
            </button>
            <button type="button" class="ms__main" @click="toggle(item.id)">
              <span class="ms__name">{{ displayName(item) }}</span>
              <span class="ms__meta">{{ relativeTime(sortTs(item)) }}</span>
            </button>
          </div>
        </div>
      </section>

      <p v-if="!groups.length" class="m-state">{{ t('mobile.sessionManage.empty') }}</p>
    </div>

    <footer class="ms__actions">
      <button
        type="button"
        class="ms__btn"
        :disabled="selected.size !== 1"
        @click="startRename"
      >
        {{ t('mobile.sessionManage.rename') }}
      </button>
      <button
        type="button"
        class="ms__btn is-danger"
        :disabled="selected.size === 0"
        @click="removeSelected"
      >
        {{ t('mobile.sessionManage.delete', { count: selected.size }) }}
      </button>
    </footer>

    <div v-if="renameVisible" class="ms__modal">
      <div class="ms__modal-mask" @click="renameVisible = false" />
      <form class="ms__modal-card" @submit.prevent="confirmRename">
        <h3 class="ms__modal-title">{{ t('mobile.sessionManage.renameTitle') }}</h3>
        <input
          v-model="renameDraft"
          class="ms__modal-input"
          :placeholder="t('mobile.sessionManage.renamePlaceholder')"
          maxlength="120"
        />
        <div class="ms__modal-actions">
          <button type="button" class="ms__btn" @click="renameVisible = false">
            {{ t('common.actions.cancel') }}
          </button>
          <button type="submit" class="ms__btn is-primary" :disabled="!renameDraft.trim()">
            {{ t('common.actions.confirm') }}
          </button>
        </div>
      </form>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 会话管理（组内）：从会话记录的位置视图点「管理」进入。
 *
 * - 列表按时间分区（今天/昨天/本周/更早）；
 * - 多选删除（进回收站，7 天可恢复）与单条重命名；
 * - 不做置顶（后端无接口）。
 */
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import MobileTopBar from './components/MobileTopBar.vue'
import { useI18n } from 'vue-i18n'
import { Message, Modal } from '@arco-design/web-vue'

import {
  batchDeleteConversations,
  getConversationPlacements,
  getRecentConversations,
  updateConversationName,
} from '@/shared/services/conversation'
import type { RecentConversation } from '@/shared/models/conversation'
import {
  DEFAULT_CONVERSATION_NAME,
  displayConversationName,
} from '@/shared/utils/conversation-display'

type SessionItem = RecentConversation & { is_running?: boolean }

const route = useRoute()
const { t } = useI18n()

const items = ref<SessionItem[]>([])
const placements = ref<Array<{ type: string; device_id?: string | null; name?: string | null }>>([])
const loading = ref(false)
const selected = ref<Set<string>>(new Set())
const renameVisible = ref(false)
const renameDraft = ref('')
const renameTarget = ref<SessionItem | null>(null)

const scopedPlace = computed(() => String(route.query.place || '').trim())

const placeLabel = computed(() => {
  if (!scopedPlace.value) return t('mobile.sessionManage.title')
  if (scopedPlace.value === 'cloud') return t('mobile.place.cloud')
  const matched = placements.value.find(
    (item) => item.type === 'device' && item.device_id === scopedPlace.value,
  )
  return matched?.name || t('mobile.place.unknownDevice')
})

const displayName = (item: SessionItem) => {
  const name = item.name === DEFAULT_CONVERSATION_NAME ? '' : item.name
  return name || item.human_message || displayConversationName(item.name, t)
}

const sortTs = (item: SessionItem) => item.latest_message_at || item.created_at || 0

const relativeTime = (ts: number) => {
  if (!ts) return ''
  const minutes = Math.floor((Date.now() - ts * 1000) / 60000)
  if (minutes < 1) return t('mobile.time.justNow')
  if (minutes < 60) return t('mobile.time.minutes', { n: minutes })
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return t('mobile.time.hours', { n: hours })
  return t('mobile.time.days', { n: Math.floor(hours / 24) })
}

const groups = computed(() => {
  const list = items.value.slice().sort((a, b) => sortTs(b) - sortTs(a))
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const dayMs = 86400000
  const buckets: Record<string, SessionItem[]> = {
    today: [],
    yesterday: [],
    thisWeek: [],
    earlier: [],
  }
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
  ].filter((group) => group.items.length)
})

const allSelected = computed(
  () => items.value.length > 0 && selected.value.size === items.value.length,
)

const toggle = (id: string) => {
  const next = new Set(selected.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selected.value = next
}

const toggleAll = () => {
  selected.value = allSelected.value
    ? new Set()
    : new Set(items.value.map((item) => item.id))
}

const load = async () => {
  loading.value = true
  try {
    try {
      const placementResp = await getConversationPlacements()
      placements.value = (placementResp.data || []) as typeof placements.value
    } catch {
      placements.value = []
    }
    const response = await getRecentConversations(100, scopedPlace.value || undefined)
    items.value = (response.data || []) as SessionItem[]
    selected.value = new Set()
  } catch {
    items.value = []
  } finally {
    loading.value = false
  }
}

const startRename = () => {
  const target = items.value.find((item) => selected.value.has(item.id))
  if (!target) return
  renameTarget.value = target
  renameDraft.value = displayName(target)
  renameVisible.value = true
}

const confirmRename = async () => {
  const target = renameTarget.value
  const name = renameDraft.value.trim()
  if (!target || !name) return
  try {
    await updateConversationName(target.id, name)
    renameVisible.value = false
    renameTarget.value = null
    Message.success(t('mobile.sessionManage.renamed'))
    await load()
  } catch {
    Message.error(t('mobile.sessionManage.renameFailed'))
  }
}

const removeSelected = () => {
  const ids = Array.from(selected.value)
  if (!ids.length) return
  Modal.confirm({
    title: t('mobile.sessionManage.deleteTitle'),
    content: t('mobile.sessionManage.deleteContent', { count: ids.length }),
    okText: t('common.actions.confirm'),
    cancelText: t('common.actions.cancel'),
    onOk: async () => {
      try {
        await batchDeleteConversations(ids, 7)
        Message.success(t('mobile.sessionManage.deleted'))
        await load()
      } catch {
        Message.error(t('mobile.sessionManage.deleteFailed'))
      }
    },
  })
}

onMounted(load)
</script>

<style scoped>
.ms__list {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 10px 14px 0;
}
.ms__toggle {
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--aicss-accent-text);
  font-size: 12px;
  font-weight: 600;
  padding: 6px 4px;
  cursor: pointer;
}
.ms__check {
  appearance: none;
  flex: 0 0 auto;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  border: 1.5px solid var(--aicss-border-strong);
  background: transparent;
  color: transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}
.ms__check.is-on {
  background: var(--aicss-accent);
  border-color: var(--aicss-accent);
  color: var(--color-white);
}
.ms__main {
  appearance: none;
  flex: 1;
  min-width: 0;
  border: 0;
  background: transparent;
  text-align: left;
  display: flex;
  flex-direction: column;
  gap: 2px;
  cursor: pointer;
}
.ms__name {
  font-size: 13px;
  font-weight: 600;
  color: var(--aicss-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ms__meta {
  font-size: 10.5px;
  color: var(--aicss-subtle);
}
.ms__actions {
  position: sticky;
  bottom: 0;
  z-index: 10;
  margin-top: auto;
  display: flex;
  gap: 10px;
  padding: 10px 14px calc(12px + env(safe-area-inset-bottom));
  border-top: 1px solid var(--aicss-border);
  background: color-mix(in srgb, var(--aicss-bg) 92%, transparent);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
}
.ms__btn {
  appearance: none;
  flex: 1;
  height: 44px;
  border-radius: 12px;
  border: 1px solid var(--aicss-border-strong);
  background: var(--aicss-surface);
  color: var(--aicss-text-2);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.ms__btn:disabled {
  opacity: 0.45;
  cursor: default;
}
.ms__btn.is-danger {
  color: var(--aicss-danger);
  border-color: var(--aicss-danger);
}
.ms__btn.is-primary {
  background: var(--aicss-accent);
  border-color: var(--aicss-accent);
  color: var(--color-white);
}
.ms__modal {
  position: fixed;
  inset: 0;
  z-index: 80;
  display: flex;
  align-items: center;
  justify-content: center;
}
.ms__modal-mask {
  position: absolute;
  inset: 0;
  background: var(--color-mask-bg);
}
.ms__modal-card {
  position: relative;
  width: min(320px, calc(100vw - 48px));
  background: var(--aicss-surface);
  border-radius: 16px;
  padding: 16px;
  box-shadow: var(--aicss-shadow-elevated);
}
.ms__modal-title {
  margin: 0 0 10px;
  font-size: 15px;
  font-weight: 700;
  color: var(--aicss-text);
}
.ms__modal-input {
  width: 100%;
  height: 40px;
  border-radius: 10px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  padding: 0 12px;
  font-size: 13px;
  outline: none;
}
.ms__modal-actions {
  display: flex;
  gap: 10px;
  margin-top: 14px;
}
</style>
