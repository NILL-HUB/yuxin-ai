<template>
  <div class="wa">
    <div class="wa-seg">
      <button type="button" class="wa-seg-item" :class="{ on: tab === 'pending' }" @click="tab = 'pending'">
        {{ t('widget.approvals.pending') }}
        <span v-if="pending.length" class="wa-badge">{{ pending.length }}</span>
      </button>
      <button type="button" class="wa-seg-item" :class="{ on: tab === 'feed' }" @click="tab = 'feed'">
        {{ t('widget.approvals.feed') }}
      </button>
    </div>

    <div class="wa-list">
      <p v-if="loading" class="wa-state">{{ t('mobile.common.loading') }}</p>

      <template v-else-if="tab === 'pending'">
        <div v-for="item in pending" :key="item.id" class="wa-card">
          <div class="wa-title">{{ item.tool_name }}</div>
          <div class="wa-desc">{{ item.reason || describeInput(item) }}</div>
          <div class="wa-risk" :class="riskClass(item.risk_level)">● {{ riskLabel(item.risk_level) }}</div>
          <div class="wa-actions">
            <button type="button" class="wa-btn ghost" :disabled="busyId === item.id" @click="cancel(item)">
              {{ t('widget.approvals.cancel') }}
            </button>
            <button type="button" class="wa-btn main" :disabled="busyId === item.id" @click="confirm(item)">
              {{ t('widget.approvals.confirm') }}
            </button>
          </div>
        </div>
        <div v-if="!pending.length" class="wa-empty">
          <p class="wa-empty-title">{{ t('widget.approvals.empty') }}</p>
          <p class="wa-empty-hint">{{ t('widget.approvals.emptyHint') }}</p>
        </div>
      </template>

      <template v-else>
        <div v-for="item in feed" :key="item.id" class="wa-card">
          <div class="wa-title">{{ item.title || item.kind }}</div>
          <MarkdownContent
            v-if="item.summary"
            :content="item.summary"
            variant="compact"
            class="wa-md"
          />
          <div class="wa-actions">
            <button type="button" class="wa-btn ghost" @click="know(item)">
              {{ t('widget.approvals.know') }}
            </button>
          </div>
        </div>
        <div v-if="!feed.length" class="wa-empty">
          <p class="wa-empty-title">{{ t('widget.approvals.feedEmpty') }}</p>
        </div>
      </template>
    </div>

    <div class="wa-foot">
      <span>{{ t('widget.approvals.sayHint') }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 组件 · 审批视图：待处理（确认/取消）+ 小钰动态（知道了）。
 * 接口与移动端审批页同源；本视图不提供行动授权/主动性设置（重管理走完整面板）。
 */
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'

import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import {
  getToolConfirmations,
  postToolConfirmationCancel,
  confirmToolConfirmation,
} from '@/shared/services/tool-confirmation'
import { listProactiveFeed, markProactiveFeedRead } from '@/shared/services/proactive-feed'
import type { ToolConfirmation } from '@/shared/models/tool-confirmation'
import type { ProactiveFeedItem } from '@/shared/services/proactive-feed'

const props = withDefaults(defineProps<{ visible?: boolean }>(), { visible: true })
const emit = defineEmits<{ (event: 'resolved'): void }>()

const { t } = useI18n()

const tab = ref<'pending' | 'feed'>('pending')
const loading = ref(false)
const busyId = ref('')
const pending = ref<ToolConfirmation[]>([])
const feed = ref<ProactiveFeedItem[]>([])

const riskLabel = (level?: string) => {
  switch (level) {
    case 'safe':
    case 'low':
      return t('widget.approvals.riskLow')
    case 'high':
    case 'sensitive':
    case 'dangerous':
      return t('widget.approvals.riskHigh')
    default:
      return t('widget.approvals.riskMedium')
  }
}

const riskClass = (level?: string) =>
  level === 'safe' || level === 'low'
    ? 'is-low'
    : level === 'high' || level === 'sensitive' || level === 'dangerous'
      ? 'is-high'
      : 'is-medium'

const describeInput = (item: ToolConfirmation) => {
  const input = item.tool_input || {}
  const text = JSON.stringify(input)
  return text && text !== '{}' ? text.slice(0, 160) : ''
}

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
    const [confirmations, feedResp] = await Promise.all([
      getToolConfirmations({ status: 'pending', page_size: 20 }).catch(() => ({
        items: [],
        total: 0,
      })),
      listProactiveFeed({ page: 1, page_size: 10 }).catch(() => ({ data: { list: [] } })),
    ])
    pending.value = (confirmations.items || []) as ToolConfirmation[]
    const payload = (feedResp as { data?: { list?: ProactiveFeedItem[] } }).data
    feed.value = payload?.list || []
  } finally {
    loading.value = false
  }
}

const confirm = async (item: ToolConfirmation) => {
  busyId.value = item.id
  try {
    await confirmToolConfirmation(item.id)
    await load({ force: true })
    emit('resolved')
  } catch {
    Message.error(t('widget.chat.failed'))
  } finally {
    busyId.value = ''
  }
}

const cancel = async (item: ToolConfirmation) => {
  busyId.value = item.id
  try {
    await postToolConfirmationCancel(item.id)
    await load({ force: true })
    emit('resolved')
  } catch {
    Message.error(t('widget.chat.failed'))
  } finally {
    busyId.value = ''
  }
}

const know = async (item: ProactiveFeedItem) => {
  try {
    await markProactiveFeedRead(item.id)
    feed.value = feed.value.filter((row) => row.id !== item.id)
  } catch {
    Message.error(t('widget.chat.failed'))
  }
}

watch(
  () => props.visible,
  (visible) => {
    if (visible) void load()
  },
)

onMounted(() => void load({ force: true }))
</script>

<style scoped>
.wa {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.wa-seg {
  flex: 0 0 auto;
  display: flex;
  gap: 6px;
  padding: 12px 12px 6px;
}
.wa-seg-item {
  flex: 1;
  height: 32px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
  color: var(--aicss-muted);
  font: inherit;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
}
.wa-seg-item.on {
  background: color-mix(in srgb, var(--aicss-accent-soft) calc(100% * var(--wv-bg-fill, 1)), transparent);
  border-color: transparent;
  color: var(--aicss-accent-text);
}
.wa-badge {
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  border-radius: 999px;
  background: var(--aicss-warning);
  color: #fff;
  font-size: 9px;
  font-weight: 800;
  display: grid;
  place-items: center;
}
.wa-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 6px 12px 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.wa-card {
  border: 1px solid var(--aicss-border-strong);
  border-radius: 14px;
  padding: 12px;
  background: color-mix(in srgb, var(--aicss-surface) calc(100% * var(--wv-bg-fill, 1)), transparent);
}
.wa-title {
  font-size: 12.5px;
  font-weight: 800;
  color: var(--aicss-text);
}
.wa-desc {
  margin: 5px 0 9px;
  font-size: 11px;
  line-height: 1.6;
  color: var(--aicss-muted);
  word-break: break-all;
}
/* 动态正文是 markdown：复用统一渲染器，字号收进组件尺寸（标题/列表/代码块不撑破卡片）。 */
.wa-md {
  margin: 5px 0 9px;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--aicss-muted);
  overflow-wrap: anywhere;
}
.wa-md :deep(.markdown-body) {
  color: inherit;
  font-size: inherit;
  line-height: inherit;
}
.wa-md :deep(.markdown-body > :first-child) {
  margin-top: 0;
}
.wa-md :deep(.markdown-body > :last-child) {
  margin-bottom: 0;
}
.wa-md :deep(.markdown-body h1),
.wa-md :deep(.markdown-body h2),
.wa-md :deep(.markdown-body h3),
.wa-md :deep(.markdown-body h4) {
  margin: 8px 0 4px;
  padding: 0;
  border: 0;
  font-size: 12.5px;
  line-height: 1.4;
}
.wa-md :deep(.markdown-body p) {
  margin: 4px 0;
}
.wa-md :deep(.markdown-body ul),
.wa-md :deep(.markdown-body ol) {
  margin: 4px 0;
  padding-left: 18px;
}
.wa-md :deep(.markdown-body pre) {
  margin: 6px 0;
  overflow-x: auto;
}
.wa-md :deep(.markdown-body code) {
  font-size: 10.5px;
  overflow-wrap: anywhere;
}
.wa-risk {
  font-size: 10px;
}
.wa-risk.is-low {
  color: var(--aicss-success);
}
.wa-risk.is-medium {
  color: var(--aicss-warning);
}
.wa-risk.is-high {
  color: var(--aicss-danger);
}
.wa-actions {
  display: flex;
  gap: 8px;
  margin-top: 10px;
}
.wa-btn {
  flex: 1;
  height: 34px;
  border-radius: 9px;
  font: inherit;
  font-size: 11.5px;
  font-weight: 700;
  cursor: pointer;
}
.wa-btn.ghost {
  border: 1px solid var(--aicss-border-strong);
  background: transparent;
  color: var(--aicss-text-2);
}
.wa-btn.main {
  border: 0;
  background: var(--aicss-accent);
  color: var(--color-white);
}
.wa-btn:disabled {
  opacity: 0.5;
  cursor: default;
}
.wa-state,
.wa-empty {
  margin: 18px 0;
  text-align: center;
}
.wa-empty-title {
  margin: 0;
  font-size: 13px;
  font-weight: 700;
  color: var(--aicss-text);
}
.wa-empty-hint {
  margin: 8px 0 0;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--aicss-muted);
}
.wa-foot {
  flex: 0 0 auto;
  padding: 8px 12px 10px;
  border-top: 1px solid var(--aicss-border);
  font-size: 10px;
  color: var(--aicss-subtle);
  text-align: center;
}
</style>
