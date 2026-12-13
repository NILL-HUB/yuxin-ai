<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import moment from 'moment'
import type { MemoryDetail, RelatedNode } from '@/shared/models/memory-graph'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'

const props = withDefaults(
  defineProps<{
    detail: MemoryDetail | null
    loading?: boolean
    decaySaving?: boolean
    /** 管理端只读视图关闭编辑/删除入口（降权仍可用）；缺省为可编辑 */
    showLifecycleActions?: boolean
  }>(),
  // 布尔 prop 缺省会被 Vue 归一成 false，必须显式给默认值：
  // 否则用户端详情页的「编辑/删除」三个入口全部消失（2026-12-13 回归）。
  { showLifecycleActions: true },
)

const emit = defineEmits<{
  (e: 'edit'): void
  (e: 'soft-delete'): void
  (e: 'hard-delete'): void
  (e: 'decay', factor: number): void
  (e: 'select-related', nodeId: string): void
}>()

const { t } = useI18n()

const hasDetail = computed(() => props.detail && props.detail.memory_id)

/**
 * 详情正文：情景（episode）读 `content`；实体（entity）**没有 content**，
 * 它的可读信息在 `name` / `summary`。历史缺陷：面板只渲染 `content`，
 * 实体详情因此恒为空（用户看到"实体存了一堆空值"）。
 */
const detailBody = computed(() => {
  const detail = props.detail
  if (!detail) return ''
  if (detail.content) return detail.content
  if (detail.name && detail.summary) {
    return t('memory.graph.detail.nameSummaryJoin', {
      name: detail.name,
      summary: detail.summary,
    })
  }
  return detail.name || detail.summary || ''
})

/** 详情标题：实体用名称，情景用正文首句兜底。 */
const detailTitle = computed(() => {
  const detail = props.detail
  if (!detail) return ''
  if (detail.name) return detail.name
  const text = detail.content || detail.summary || ''
  return text.length > 24 ? `${text.slice(0, 24)}…` : text
})

// 降权滑杆（本地态；点击应用后把因子抛给父组件执行）
const decayFactor = ref(0.5)
// 权重缺失语义为"未衰减"：服务端已兜底 1.0，这里再兜一层防旧响应
const currentWeight = computed(() => {
  const value = props.detail?.weight
  return typeof value === 'number' && Number.isFinite(value) ? value : 1
})
const decayPreview = computed(() =>
  Math.max(0, Math.min(1, currentWeight.value * (1 - decayFactor.value))),
)
const applyDecay = () => {
  emit('decay', Math.round(decayFactor.value * 100) / 100)
}

const typeLabel = (type?: string) => {
  if (!type) return '-'
  const key = `memory.memoryType.${type}`
  const translated = t(key)
  return translated === key ? t('memory.memoryType.unknown') : translated
}

// 置信度展示：兼容 0-1 与 0-100 两种后端标度
const formatConfidence = (value?: number) => {
  if (value === undefined || value === null || Number.isNaN(value)) return ''
  const v = Math.abs(value) > 1 ? value : value * 100
  return `${Math.round(v)}%`
}

const formatTime = (value?: string) => {
  if (!value) return '-'
  const date = moment(value)
  return date.isValid() ? date.format('MM-DD HH:mm') : value
}

const timeAgo = (value?: string) => {
  if (!value) return '-'
  const diff = moment().diff(moment(value), 'hour')
  if (diff < 1) return t('memory.graph.detail.timeJustNow')
  if (diff < 24) return t('memory.graph.detail.timeHoursAgo', { count: diff })
  const days = moment().diff(moment(value), 'day')
  if (days < 30) return t('memory.graph.detail.timeDaysAgo', { count: days })
  return formatTime(value)
}

// 关联节点文案：优先用节点自身的可读标识（实体 name / 情景 content 摘要），
// 没有才退回截断 id——只显示 id 时用户看到的是"一串看不懂的 UUID 片段"。
const relatedLabel = (rel: RelatedNode) => {
  const readable = rel.name || rel.summary || rel.content || ''
  if (readable) return readable.length > 18 ? `${readable.slice(0, 18)}…` : readable
  const id = rel.node_id
  return id.length > 18 ? `${id.slice(0, 10)}…${id.slice(-4)}` : id
}

const handleEdit = () => emit('edit')
const handleSoftDelete = () => emit('soft-delete')
const handleHardDelete = () => emit('hard-delete')
const handleSelectRelated = (nodeId: string) => emit('select-related', nodeId)
</script>

<template>
  <div class="detail-shell flex h-full flex-col p-5">
    <!-- 空态 -->
    <div
      v-if="!loading && !hasDetail"
      class="flex flex-1 flex-col items-center justify-center py-16 text-center text-muted"
    >
      <span class="detail-empty-ico"><icon-bookmark /></span>
      <p class="mt-3 text-sm font-medium text-text-2">{{ t('memory.graph.detail.title') }}</p>
      <p class="mt-1 text-xs">{{ t('memory.graph.selectNodeHint') }}</p>
    </div>

    <a-spin v-else :loading="loading" class="block flex-1 detail-scroll">
      <!-- 详情 -->
      <div v-if="hasDetail" class="flex h-full flex-col">
        <!-- 头部：标题 + 类型胶囊 -->
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <h3 class="detail-title text-lg font-bold tracking-tight">{{ detailTitle || t('memory.graph.detail.title') }}</h3>
            <p class="mt-1 text-xs text-muted">
              {{ typeLabel(detail!.memory_type) }}
              <template v-if="detail!.entity_type"> · {{ detail!.entity_type }}</template>
              <template v-if="detail!.confidence !== undefined && detail!.confidence !== null"> · {{ t('memory.graph.detail.confidence', { value: formatConfidence(detail!.confidence) }) }}</template>
            </p>
          </div>
          <span class="detail-type-pill" :class="currentWeight > 0.7 ? 'pill-hot' : currentWeight > 0.35 ? 'pill-warm' : 'pill-cold'">
            <span class="pill-dot"></span>
            {{ currentWeight > 0.7 ? t('memory.graph.detail.tierHot') : currentWeight > 0.35 ? t('memory.graph.detail.tierWarm') : t('memory.graph.detail.tierCold') }}
          </span>
        </div>

        <!-- 记忆内容：情景给正文，实体给"名称：描述" -->
        <div class="detail-content mt-4">
          <MarkdownContent
            :content="detailBody"
            variant="compact"
            :empty-text="t('memory.graph.detail.emptyText')"
            class="text-sm leading-relaxed text-text-2"
          />
        </div>

        <!-- 元信息行 -->
        <div class="mt-4 space-y-2.5 text-xs text-muted">
          <p class="flex items-center gap-2">
            <icon-message class="detail-meta-ico shrink-0" />
            {{ detail!.source_conversation_id
              ? t('memory.graph.detail.sourceConversation', { id: detail!.source_conversation_id.slice(0, 8) })
              : t('memory.graph.detail.sourceDefault') }}
          </p>
          <p class="flex items-center gap-2">
            <icon-clock-circle class="detail-meta-ico shrink-0" />
            {{ t('memory.graph.detail.updatedAt', { time: timeAgo(detail!.last_accessed_at || detail!.created_at) }) }}
          </p>
          <p v-if="detail!.created_at" class="flex items-center gap-2">
            <icon-schedule class="detail-meta-ico shrink-0" />
            {{ t('memory.graph.detail.createdAt', { time: formatTime(detail!.created_at) }) }}
          </p>
          <p class="flex items-center gap-2">
            <icon-safe class="detail-meta-ico shrink-0" />
            {{ t('memory.graph.detail.weightLabel') }}<span class="detail-weight">{{ currentWeight.toFixed(2) }}</span>
          </p>
        </div>

        <!-- 降权内联滑杆 -->
        <div class="detail-decay mt-4 rounded-[var(--aicss-radius-sm)] bg-surface-2 p-3">
          <div class="flex items-center justify-between text-xs">
            <span class="flex items-center gap-1.5 text-muted">
              <icon-minus-circle class="detail-meta-ico" />
              {{ t('memory.graph.detail.decayTitle') }}
            </span>
            <span class="font-mono text-text">{{ decayPreview.toFixed(2) }}</span>
          </div>
          <input
            v-model.number="decayFactor"
            type="range"
            min="0"
            max="0.9"
            step="0.05"
            :aria-label="t('memory.graph.detail.decayAriaLabel')"
            class="detail-range mt-2"
          />
          <button
            type="button"
            class="detail-decay-btn mt-2"
            :class="{ 'is-loading': decaySaving }"
            :disabled="decaySaving || decayFactor === 0"
            @click="applyDecay"
          >
            <icon-down v-if="!decaySaving" class="detail-btn-ico" />
            {{ decaySaving ? t('memory.graph.detail.decaySaving') : t('memory.graph.detail.decayApply') }}
          </button>
        </div>

        <!-- 关联记忆 -->
        <div v-if="detail!.related && detail!.related.length > 0" class="mt-4">
          <div class="mb-2 text-xs font-medium text-muted">{{ t('memory.graph.relatedLabel') }}</div>
          <div class="flex flex-wrap gap-1.5">
            <button
              v-for="(rel, idx) in (detail!.related || []).slice(0, 6)"
              :key="idx"
              type="button"
              class="related-chip"
              @click="handleSelectRelated(rel.node_id)"
            >
              {{ relatedLabel(rel) }}
              <span class="related-w">w{{ rel.weight?.toFixed(2) ?? '-' }}</span>
            </button>
          </div>
        </div>

        <!-- 底部操作组 -->
        <div
          v-if="showLifecycleActions !== false"
          class="mt-auto space-y-2 border-t border-border pt-4"
          style="margin-top: auto"
        >
          <button type="button" class="detail-action" @click="handleEdit">
            <icon-edit class="detail-btn-ico" />
            {{ t('memory.graph.detail.editAction') }}
          </button>
          <button type="button" class="detail-action" @click="handleSoftDelete">
            <icon-delete class="detail-btn-ico" />
            {{ t('memory.graph.detail.softDeleteAction') }}
          </button>
          <button type="button" class="detail-action detail-action-danger" @click="handleHardDelete">
            <icon-delete class="detail-btn-ico" />
            {{ t('memory.graph.detail.hardDeleteAction') }}
          </button>
        </div>
      </div>
    </a-spin>
  </div>
</template>

<style scoped>
/* ============================================================
   记忆详情面板 · 粉色自绘（对齐原型 memory.html 右侧面板）
   ============================================================ */
.detail-title {
  color: var(--aicss-text);
  font-family: var(--aicss-font-serif, Georgia, 'Songti SC', serif);
  letter-spacing: -0.01em;
  /* 长名称/长词不撑破头部（与正文同一策略） */
  overflow-wrap: anywhere;
  word-break: break-word;
}
/* 内容超长时面板内部滚动：flex 子项要能滚动必须 min-height:0，
   否则长正文（实测最长 ~2000 字）会把卡片撑破、按钮被挤出可视区 */
.detail-shell :deep(.detail-scroll) {
  min-height: 0;
  overflow-y: auto;
}
.detail-empty-ico {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 64px;
  height: 64px;
  border-radius: 50%;
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent);
  font-size: 28px;
}
.detail-empty-ico :deep(svg) {
  width: 28px;
  height: 28px;
}

/* 类型胶囊 */
.detail-type-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.04em;
}
.pill-hot {
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}
.pill-warm {
  background: var(--aicss-surface-2);
  color: var(--aicss-text-2);
}
.pill-cold {
  background: var(--aicss-bg-subtle);
  color: var(--aicss-muted);
}
.pill-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

/* 内容 */
.detail-content {
  padding: 12px 14px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-bg-subtle);
}
.detail-content p {
  color: var(--aicss-text-2);
  line-height: 1.75;
  /* 长 URL / 无空格长串断行，避免直接出框 */
  overflow-wrap: anywhere;
  word-break: break-word;
}

.detail-meta-ico {
  color: var(--aicss-accent);
  font-size: 13px;
}
.detail-meta-ico :deep(svg) {
  width: 13px;
  height: 13px;
}
.detail-weight {
  color: var(--aicss-accent-text);
  font-family: var(--aicss-font-mono, ui-monospace, monospace);
  font-weight: 700;
}

/* 降权 */
.detail-decay {
  border: 1px solid var(--aicss-border);
}
.detail-range {
  display: block;
  width: 100%;
  height: 6px;
  appearance: none;
  border-radius: 999px;
  background: linear-gradient(90deg, var(--aicss-accent), var(--aicss-accent-soft));
  outline: none;
  cursor: pointer;
}
.detail-range::-webkit-slider-thumb {
  appearance: none;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #fff;
  border: 3px solid var(--aicss-accent);
  box-shadow: 0 1px 4px rgba(233, 30, 99, 0.4);
  cursor: pointer;
}
.detail-range::-moz-range-thumb {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: #fff;
  border: 3px solid var(--aicss-accent);
  cursor: pointer;
}
.detail-decay-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 13px;
  border: none;
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
  font-size: 12px;
  font-weight: 600;
  font-family: inherit;
  cursor: pointer;
  transition:
    background 0.2s ease,
    opacity 0.2s ease;
}
.detail-decay-btn:hover:not(:disabled) {
  background: color-mix(in srgb, var(--aicss-accent) 20%, transparent);
}
.detail-decay-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* 关联记忆 chips */
.related-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 170px;
  padding: 5px 11px;
  border: 1px solid var(--aicss-border);
  border-radius: 999px;
  background: var(--aicss-surface);
  color: var(--aicss-text-2);
  font-size: 11px;
  font-family: var(--aicss-font-mono, ui-monospace, monospace);
  cursor: pointer;
  transition:
    border-color 0.2s ease,
    background 0.2s ease;
}
.related-chip:hover {
  border-color: var(--aicss-accent);
  background: var(--aicss-accent-soft);
}
.related-w {
  color: var(--aicss-muted);
}

/* 操作按钮 */
.detail-action {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  width: 100%;
  height: 36px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface);
  color: var(--aicss-text);
  font-size: 13px;
  font-weight: 500;
  font-family: inherit;
  cursor: pointer;
  transition:
    border-color 0.2s ease,
    background 0.2s ease,
    color 0.2s ease;
}
.detail-action:hover {
  border-color: var(--aicss-border-strong);
  background: var(--aicss-bg-subtle);
}
.detail-action-danger {
  border-color: transparent;
  background: linear-gradient(135deg, #e8456f, #c2185b);
  color: #fff;
}
.detail-action-danger:hover {
  background: linear-gradient(135deg, #d63a63, #ad1457);
  border-color: transparent;
}
.detail-btn-ico {
  font-size: 14px;
}
.detail-btn-ico :deep(svg) {
  width: 14px;
  height: 14px;
}
</style>
