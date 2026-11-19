<script setup lang="ts">
/**
 * 定时任务聚合卡的**列表壳**（侧边栏 / 最近对话弹窗 / 会话搜索页共用）。
 *
 * 为什么不把「按任务聚合」的三处入口各写一遍：这三处已经共用
 * `ScheduleGroupCard`，但外层「是否可折叠、是否限量」此前各写各的；
 * 侧边栏任务卡一多就会无限向下堆叠。本组件把「分组标题可折叠 +
 * 默认最多 5 张任务卡 + 展开更多/收起」收在一处，改一处即三处一致。
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import ScheduleGroupCard from '@/shared/components/chat/ScheduleGroupCard.vue'
import type { ScheduleGroup } from '@/shared/models/conversation'

const props = withDefaults(
  defineProps<{
    groups: ScheduleGroup[]
    /** 紧凑模式：侧边栏/弹窗窄容器内使用 */
    dense?: boolean
    /** 是否渲染自带的分组标题（搜索页已有自己的标题，无需重复） */
    showHeader?: boolean
  }>(),
  { dense: false, showHeader: false },
)

const emit = defineEmits<{
  /** 进入某次执行的会话（读历史 + 继续对话） */
  (e: 'open-conversation', conversationId: string): void
}>()

const { t } = useI18n()

/** 默认最多展示的任务卡数量；其余通过「展开更多」查看，避免列表无限堆叠 */
const VISIBLE_GROUPS_PER_SECTION = 5
const collapsed = ref(false)
const expanded = ref(false)

const visibleGroups = computed(() => {
  if (collapsed.value) return []
  return expanded.value ? props.groups : props.groups.slice(0, VISIBLE_GROUPS_PER_SECTION)
})

const hiddenCount = computed(() => {
  if (collapsed.value) return 0
  return Math.max(0, props.groups.length - visibleGroups.value.length)
})
</script>

<template>
  <div class="flex flex-col">
    <button
      v-if="showHeader"
      type="button"
      data-testid="schedule-group-list-toggle"
      class="flex h-7 items-center gap-1.5 rounded-[var(--aicss-radius)] px-1 text-[11px] font-semibold tracking-wide text-subtle transition-colors hover:bg-surface-2 hover:text-text"
      :aria-expanded="!collapsed"
      @click="collapsed = !collapsed"
    >
      <icon-down
        class="h-3 w-3 shrink-0 transition-transform duration-200"
        :class="collapsed ? '-rotate-90' : ''"
      />
      <span class="truncate">{{ t('chat.schedules.task') }}</span>
      <span class="ml-auto shrink-0 font-normal">
        {{ t('layout.sidebar.conversationGroups.count', { count: groups.length }) }}
      </span>
    </button>

    <div v-if="!collapsed" class="flex flex-col gap-0.5">
      <schedule-group-card
        v-for="group in visibleGroups"
        :key="group.schedule_task_id"
        :group="group"
        :dense="dense"
        @open-conversation="(conversationId) => emit('open-conversation', conversationId)"
      />
      <button
        v-if="hiddenCount > 0"
        type="button"
        data-testid="schedule-group-list-more"
        class="flex h-7 items-center gap-1.5 rounded-[var(--aicss-radius)] px-2 text-xs text-brand-text transition-colors hover:bg-brand-soft"
        @click="expanded = true"
      >
        <icon-down class="h-3 w-3 shrink-0" />
        {{ t('chat.schedules.showMore', { count: hiddenCount }) }}
      </button>
      <button
        v-else-if="expanded && groups.length > VISIBLE_GROUPS_PER_SECTION"
        type="button"
        data-testid="schedule-group-list-less"
        class="flex h-7 items-center gap-1.5 rounded-[var(--aicss-radius)] px-2 text-xs text-subtle transition-colors hover:bg-surface-2 hover:text-text"
        @click="expanded = false"
      >
        <icon-up class="h-3 w-3 shrink-0" />
        {{ t('chat.schedules.showLess') }}
      </button>
    </div>
  </div>
</template>
