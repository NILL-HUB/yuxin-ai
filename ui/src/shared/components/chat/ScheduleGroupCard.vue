<script setup lang="ts">
/**
 * 定时任务聚合卡（会话列表里「按任务聚合」的那一条）。
 *
 * 为什么独立成组件：会话列表有**三处入口**（侧边栏、最近对话弹窗、会话搜索页），
 * 定时任务的聚合展示必须三处一致 —— 样式与交互集中在此组件内部，调用处只传数据
 * 与监听事件，避免"侧边栏改了、搜索页没改"的不一致（历史教训）。
 *
 * 交互层级：任务卡（任务名 · 频率 · 执行次数）→ 展开**日期列表**（10-12、10-11…）
 * → 点日期展开该天**执行明细**（时刻 + 问/答摘要）→ 点某次进入该次执行的会话
 * （可读历史、继续对话）。日期与执行明细均**惰性加载**，首次展开才请求。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import { getScheduleGroupRuns } from '@/shared/services/conversation'
import type { ScheduleGroup, ScheduleGroupRun } from '@/shared/models/conversation'
import { getErrorMessage } from '@/shared/utils/error'

const props = withDefaults(
  defineProps<{
    group: ScheduleGroup
    /** 紧凑模式：弹窗/侧边栏窄容器内使用 */
    dense?: boolean
  }>(),
  { dense: false },
)

const emit = defineEmits<{
  /** 进入某次执行的会话（读历史 + 继续对话） */
  (e: 'open-conversation', conversationId: string): void
}>()

const { t } = useI18n()

const isOpen = ref(false)
/** 已展开的日期（可能多个） */
const openDates = ref<Record<string, boolean>>({})
/** 日期 → 该天执行明细（惰性加载后缓存） */
const runsByDate = ref<Record<string, ScheduleGroupRun[]>>({})
const loadingDate = ref('')

/**
 * 卡片内的默认限量：任务运行久了日期会很长，单日高频任务明细也会很长，
 * 全部铺开同样会「无限堆叠」。默认各展示前 N 条，其余按需展开。
 */
const VISIBLE_DATES_PER_CARD = 5
const VISIBLE_RUNS_PER_DATE = 8
const datesExpanded = ref(false)
const expandedRunDates = ref<Set<string>>(new Set())

const visibleDates = computed(() =>
  datesExpanded.value
    ? props.group.dates
    : props.group.dates.slice(0, VISIBLE_DATES_PER_CARD),
)
const hiddenDateCount = computed(() =>
  Math.max(0, props.group.dates.length - visibleDates.value.length),
)
const visibleRuns = (date: string) => {
  const runs = runsByDate.value[date] || []
  return expandedRunDates.value.has(date) ? runs : runs.slice(0, VISIBLE_RUNS_PER_DATE)
}
const hiddenRunCount = (date: string) => {
  const runs = runsByDate.value[date] || []
  return Math.max(0, runs.length - visibleRuns(date).length)
}
const expandRuns = (date: string) => {
  const next = new Set(expandedRunDates.value)
  next.add(date)
  expandedRunDates.value = next
}
const collapseRuns = (date: string) => {
  const next = new Set(expandedRunDates.value)
  next.delete(date)
  expandedRunDates.value = next
}

/** 频率文案：优先用后端可读化（cron_humanized），缺失时退回触发类型 */
const scheduleText = computed(() => {
  const humanized = (props.group.cron_humanized || '').trim()
  if (humanized) return humanized
  return props.group.trigger_type || ''
})

/** 日期键 `2026-10-12` → `10-12`（列表里年份重复，短格式更易读） */
const shortDate = (date: string) => {
  const parts = String(date || '').split('-')
  return parts.length === 3 ? `${parts[1]}-${parts[2]}` : date
}

const timeOf = (timestamp: number) => {
  const date = new Date(timestamp * 1000)
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

const toggleCard = () => {
  isOpen.value = !isOpen.value
}

/** 展开/收起某一天：展开时若未加载过则拉取该天明细 */
const toggleDate = async (date: string) => {
  const next = !openDates.value[date]
  openDates.value = { ...openDates.value, [date]: next }
  if (!next || runsByDate.value[date]) return
  loadingDate.value = date
  try {
    const resp = await getScheduleGroupRuns(props.group.schedule_task_id, date)
    runsByDate.value = { ...runsByDate.value, [date]: resp.data || [] }
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('chat.schedules.loadRunsFailed')))
  } finally {
    loadingDate.value = ''
  }
}

const openConversation = (conversationId: string) => {
  if (!conversationId) return
  emit('open-conversation', conversationId)
}
</script>

<template>
  <div class="schedule-group" :class="{ 'is-dense': dense }">
    <!-- 任务行：任务名 · 频率 · 执行次数 -->
    <button type="button" class="group-head" @click="toggleCard">
      <icon-schedule class="head-ico" />
      <span class="head-main">
        <span class="task-name">{{ group.task_name || t('chat.schedules.untitledTask') }}</span>
        <span class="task-meta">
          {{ scheduleText }}
          <template v-if="group.run_count > 0"> · {{ t('chat.schedules.runCount', { count: group.run_count }) }}</template>
          <template v-if="group.task_deleted"> · {{ t('chat.schedules.taskDeleted') }}</template>
          <template v-else-if="!group.enabled"> · {{ t('chat.schedules.taskPaused') }}</template>
        </span>
      </span>
      <icon-down class="head-chevron" :class="{ 'is-open': isOpen }" />
    </button>

    <!-- 日期列表 -->
    <div v-if="isOpen" class="date-list">
      <p v-if="!group.dates.length" class="empty-hint">{{ t('chat.schedules.noRunsYet') }}</p>
      <div v-for="item in visibleDates" :key="item.date" class="date-block">
        <button type="button" class="date-row" @click="toggleDate(item.date)">
          <icon-calendar class="date-ico" />
          <span class="date-text">{{ shortDate(item.date) }}</span>
          <span class="date-count">{{ t('chat.schedules.dateCount', { count: item.count }) }}</span>
          <icon-down class="date-chevron" :class="{ 'is-open': openDates[item.date] }" />
        </button>
        <div v-if="openDates[item.date]" class="run-list">
          <p v-if="loadingDate === item.date" class="empty-hint">{{ t('chat.schedules.loading') }}</p>
          <template v-else>
            <p v-if="!(runsByDate[item.date] || []).length" class="empty-hint">
              {{ t('chat.schedules.noRunsYet') }}
            </p>
            <button
              v-for="run in visibleRuns(item.date)"
              :key="run.conversation_id"
              type="button"
              class="run-row"
              @click="openConversation(run.conversation_id)"
            >
              <span class="run-time">{{ timeOf(run.created_at) }}</span>
              <span class="run-text">{{ run.ai_message || run.human_message }}</span>
            </button>
            <button
              v-if="hiddenRunCount(item.date) > 0"
              type="button"
              class="more-row"
              data-testid="schedule-card-runs-more"
              @click="expandRuns(item.date)"
            >
              <icon-down class="more-ico" />
              {{ t('chat.schedules.showMore', { count: hiddenRunCount(item.date) }) }}
            </button>
            <button
              v-else-if="expandedRunDates.has(item.date)"
              type="button"
              class="more-row is-muted"
              data-testid="schedule-card-runs-less"
              @click="collapseRuns(item.date)"
            >
              <icon-up class="more-ico" />
              {{ t('chat.schedules.showLess') }}
            </button>
          </template>
        </div>
      </div>
      <button
        v-if="hiddenDateCount > 0"
        type="button"
        class="more-row"
        data-testid="schedule-card-dates-more"
        @click="datesExpanded = true"
      >
        <icon-down class="more-ico" />
        {{ t('chat.schedules.showMore', { count: hiddenDateCount }) }}
      </button>
      <button
        v-else-if="datesExpanded && group.dates.length > VISIBLE_DATES_PER_CARD"
        type="button"
        class="more-row is-muted"
        data-testid="schedule-card-dates-less"
        @click="datesExpanded = false"
      >
        <icon-up class="more-ico" />
        {{ t('chat.schedules.showLess') }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.schedule-group {
  border-radius: var(--aicss-radius-sm);
  overflow: hidden;
}

.group-head {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 8px 10px;
  border: none;
  border-radius: var(--aicss-radius-sm);
  background: transparent;
  color: var(--aicss-text);
  font-family: inherit;
  text-align: left;
  cursor: pointer;
  transition: background 0.18s ease;
}
.group-head:hover {
  background: var(--aicss-bg-subtle);
}

.head-ico {
  flex-shrink: 0;
  font-size: 15px;
  color: var(--aicss-accent);
}

.head-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  gap: 1px;
}

.task-name {
  overflow: hidden;
  font-size: 13px;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-meta {
  overflow: hidden;
  color: var(--aicss-muted);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.head-chevron,
.date-chevron {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--aicss-muted);
  transition: transform 0.18s ease;
}
.head-chevron.is-open,
.date-chevron.is-open {
  transform: rotate(180deg);
}

.date-list {
  padding: 0 4px 6px 24px;
}

.date-block + .date-block {
  margin-top: 2px;
}

.date-row {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  padding: 5px 8px;
  border: none;
  border-radius: var(--aicss-radius-sm);
  background: transparent;
  color: var(--aicss-text-2);
  font-family: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.date-row:hover {
  background: var(--aicss-bg-subtle);
}

.date-ico {
  font-size: 12px;
  color: var(--aicss-muted);
}

.date-text {
  font-weight: 500;
}

.date-count {
  flex: 1;
  color: var(--aicss-muted);
  font-size: 11px;
}

.run-list {
  padding: 2px 0 4px 18px;
}

.run-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  width: 100%;
  padding: 5px 8px;
  border: none;
  border-radius: var(--aicss-radius-sm);
  background: transparent;
  color: var(--aicss-text-2);
  font-family: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.run-row:hover {
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}

.run-time {
  flex-shrink: 0;
  color: var(--aicss-muted);
  font-family: var(--aicss-font-mono, ui-monospace, monospace);
  font-size: 11px;
}

.run-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 「展开更多 / 收起」：列表内的轻量行内按钮，不额外套卡片 */
.more-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 5px 8px;
  border: none;
  border-radius: var(--aicss-radius-sm);
  background: transparent;
  color: var(--aicss-accent-text);
  font-family: inherit;
  font-size: 11px;
  text-align: left;
  cursor: pointer;
  transition: background 0.18s ease;
}
.more-row:hover {
  background: var(--aicss-accent-soft);
}
.more-row.is-muted {
  color: var(--aicss-muted);
}
.more-row.is-muted:hover {
  background: var(--aicss-bg-subtle);
  color: var(--aicss-text);
}

.more-ico {
  flex-shrink: 0;
  font-size: 11px;
}

.empty-hint {
  padding: 5px 8px;
  color: var(--aicss-muted);
  font-size: 11px;
}

.is-dense .group-head {
  padding: 6px 8px;
}
.is-dense .task-name {
  font-size: 12px;
}
</style>
