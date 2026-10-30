<template>
  <AppModal
    v-model:visible="visibleModel"
    :title="t('mobile.schedules.detailTitle')"
    hide-footer
    width="92vw"
  >
    <div class="m-schedule">
      <div v-if="group" class="m-schedule__head">
        <span class="m-schedule__name">{{ group.task_name }}</span>
        <span class="m-schedule__meta">
          {{ t('mobile.schedules.runCount', { count: group.run_count }) }}
        </span>
      </div>
      <p v-if="loading" class="m-schedule__state">{{ t('mobile.common.loading') }}</p>
      <p v-else-if="!runs.length" class="m-schedule__state">{{ t('mobile.schedules.noRuns') }}</p>
      <template v-else>
        <button
          v-for="run in runs"
          :key="run.conversation_id"
          type="button"
          class="m-schedule__run"
          @click="openRun(run.conversation_id)"
        >
          <span class="m-schedule__run-main">
            <span class="m-schedule__run-name">{{
              run.name || run.human_message || t('mobile.sessions.untitled')
            }}</span>
            <span class="m-schedule__run-meta">{{ formatTime(run.created_at) }}</span>
          </span>
          <icon-right class="m-schedule__chev" />
        </button>
      </template>
    </div>
  </AppModal>
</template>

<script setup lang="ts">
/**
 * 移动端定时任务运行记录。
 *
 * 新版会话结构把定时任务会话按任务聚合（桌面侧栏 `ScheduleGroupCard`），
 * 移动端不能再用 `/conversations/recent` 看到它们；本弹窗按任务列出运行记录，
 * 点一次运行进入对应会话，继续查看上下文或追问。
 */
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import AppModal from '@/shared/components/AppModal.vue'
import { getScheduleGroupRuns } from '@/shared/services/conversation'
import type { ScheduleGroup, ScheduleGroupRun } from '@/shared/models/conversation'

const props = withDefaults(
  defineProps<{
    visible: boolean
    group?: ScheduleGroup | null
  }>(),
  { group: null },
)

const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
  (e: 'open', conversationId: string): void
}>()

const { t } = useI18n()
const runs = ref<ScheduleGroupRun[]>([])
const loading = ref(false)

const visibleModel = computed({
  get: () => props.visible,
  set: (value: boolean) => emit('update:visible', value),
})

const formatTime = (ts: number) => {
  if (!ts) return ''
  const date = new Date(ts * 1000)
  return `${date.getMonth() + 1}-${String(date.getDate()).padStart(2, '0')} ${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

const load = async () => {
  const group = props.group
  if (!group) {
    runs.value = []
    return
  }
  loading.value = true
  try {
    const resp = await getScheduleGroupRuns(group.schedule_task_id, '', 100)
    runs.value = [...(resp.data || [])].sort((a, b) => b.created_at - a.created_at)
  } catch {
    runs.value = []
  } finally {
    loading.value = false
  }
}

const openRun = (conversationId: string) => {
  emit('open', conversationId)
  visibleModel.value = false
}

watch(
  () => [props.visible, props.group?.schedule_task_id],
  () => {
    if (props.visible) void load()
  },
  { immediate: true },
)
</script>

<style scoped>
.m-schedule {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.m-schedule__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--aicss-border);
}
.m-schedule__name {
  font-size: 14px;
  font-weight: 500;
  color: var(--aicss-text);
}
.m-schedule__meta {
  font-size: 11.5px;
  color: var(--aicss-muted);
}
.m-schedule__state {
  margin: 12px 0;
  text-align: center;
  color: var(--aicss-muted);
  font-size: 12.5px;
}
.m-schedule__run {
  appearance: none;
  font: inherit;
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 10px 8px;
  border: none;
  border-bottom: 1px solid var(--aicss-border);
  background: transparent;
  color: var(--aicss-text-2);
  text-align: left;
  cursor: pointer;
}
.m-schedule__run:last-child {
  border-bottom: none;
}
.m-schedule__run-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.m-schedule__run-name {
  font-size: 13px;
  color: var(--aicss-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.m-schedule__run-meta {
  font-size: 11px;
  color: var(--aicss-subtle);
}
.m-schedule__chev {
  color: var(--aicss-subtle);
}
</style>
