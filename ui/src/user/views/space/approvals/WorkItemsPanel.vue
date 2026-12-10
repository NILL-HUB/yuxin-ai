<template>
  <div class="flex flex-col gap-3">
    <div class="flex items-center justify-between gap-3">
      <div class="flex flex-wrap items-center gap-2">
        <p class="text-xs text-subtle">{{ t('approvals.workItems.hint') }}</p>
        <AppTag v-if="attentionCount > 0" variant="warning" size="small">
          {{ t('approvals.workItems.attentionCount', { count: attentionCount }) }}
        </AppTag>
      </div>
      <AppButton variant="secondary" size="small" :loading="loading" @click="load">
        {{ t('approvals.refresh') }}
      </AppButton>
    </div>

    <AppEmpty
      v-if="!loading && !items.length"
      variant="inline"
      :title="t('approvals.workItems.empty')"
      :hint="t('approvals.workItems.emptyHint')"
    />

    <AppCard
      v-for="item in items"
      :key="item.id"
      variant="outline"
      padding="medium"
      actions-visible="always"
    >
      <template #title>
        <div class="flex flex-wrap items-center gap-2">
          <span class="font-medium text-primary">{{ item.title }}</span>
          <AppTag :variant="stateVariant(item.state)" size="small">
            {{ t(`approvals.workItems.states.${item.state}`) }}
          </AppTag>
          <AppTag variant="neutral" size="small">
            {{ t(`approvals.workItems.kinds.${item.kind}`) }}
          </AppTag>
        </div>
      </template>

      <div class="flex flex-col gap-1 text-sm text-text-2">
        <p v-if="item.summary" class="whitespace-pre-wrap">{{ item.summary }}</p>
        <p v-if="item.state_reason" class="text-xs text-subtle">
          {{ item.state_reason }}
        </p>
        <p v-if="lastReportText(item)" class="text-xs text-subtle">
          {{ lastReportText(item) }}
        </p>
        <p v-if="item.mandate" class="text-xs text-subtle">
          {{ t('approvals.workItems.mandate', {
            scope: t(`approvals.workItems.scopes.${item.mandate.scope}`),
            strength: t(`approvals.workItems.strengths.${item.mandate.strength}`),
          }) }}
        </p>
      </div>

      <template #actions>
        <AppButton
          v-if="item.resumable"
          size="small"
          :loading="actionId === item.id"
          @click="resume(item)"
        >
          {{ t('approvals.workItems.resume') }}
        </AppButton>
        <AppButton
          v-if="item.kind === 'chat_run' && !isTerminal(item.state)"
          variant="danger"
          size="small"
          :loading="actionId === item.id"
          @click="cancel(item)"
        >
          {{ t('approvals.workItems.cancel') }}
        </AppButton>
        <AppButton variant="text" size="small" @click="toggle(item.id)">
          {{ expandedId === item.id ? t('approvals.workItems.hideDetail') : t('approvals.workItems.detail') }}
        </AppButton>
      </template>

      <div
        v-if="expandedId === item.id"
        class="mt-3 flex flex-col gap-2 rounded-lg border border-border-c/60 bg-surface-2/40 p-3 text-xs text-text-2"
      >
        <p v-if="item.kind === 'chat_run' && item.assignment?.run_id" class="text-subtle">
          run: {{ item.assignment.run_id }}
        </p>
        <div v-if="item.events.length" class="flex flex-col gap-1">
          <p class="font-medium text-text">{{ t('approvals.workItems.timeline') }}</p>
          <p v-for="(event, index) in item.events.slice(0, 8)" :key="index" class="text-subtle">
            {{ formatTime(event.created_at) }} · {{ stateLabel(event.from_state) }} → {{ stateLabel(event.to_state) }} · {{ event.reason }}
          </p>
        </div>
        <p v-else class="text-subtle">{{ t('approvals.workItems.noEvents') }}</p>
      </div>
    </AppCard>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'

import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { formatNaiveUtcIso } from '@/shared/utils/time-formatter'
import { getProactiveFeedAttentionCount } from '@/shared/services/proactive-feed'
import {
  cancelWorkItem,
  listWorkItems,
  resumeWorkItem,
  type WorkItem,
  type WorkItemState,
} from '@/shared/services/work-items'

const { t, te } = useI18n()

const loading = ref(false)
const items = ref<WorkItem[]>([])
const attentionCount = ref(0)
const actionId = ref('')
const expandedId = ref('')

const TERMINAL: WorkItemState[] = ['done', 'cancelled']

const isTerminal = (state: WorkItemState) => TERMINAL.includes(state)

const stateVariant = (state: WorkItemState) => {
  if (state === 'done') return 'success'
  if (state === 'failed' || state === 'blocked') return 'danger'
  if (state === 'review' || state === 'waiting_person') return 'warning'
  if (state === 'running') return 'brand'
  return 'neutral'
}

const stateLabel = (state?: string) => {
  if (!state) return '—'
  const key = `approvals.workItems.states.${state}`
  // 未知状态回退为可读文案（带原值便于排障），禁止把内部枚举直接展示给用户
  return te(key) ? t(key) : t('approvals.workItems.states.unknown', { value: state })
}

const formatTime = (value: string) => {
  if (!value) return ''
  // naive UTC 直接 new Date() 会被当本地时间（偏 8 小时），统一走 formatNaiveUtcIso。
  return formatNaiveUtcIso(value) || value
}

const lastReportText = (item: WorkItem) => {
  const report = item.last_report || {}
  const summary = String(report.summary || '')
  const kind = String(report.kind || '')
  if (!summary && !kind) return ''
  return kind ? `${kind}: ${summary}` : summary
}

const load = async () => {
  loading.value = true
  try {
    const [response, attention] = await Promise.all([
      listWorkItems({ state: 'needs_person', page: 1, page_size: 50 }),
      getProactiveFeedAttentionCount(),
    ])
    items.value = response.data.items
    attentionCount.value = attention.data.count
  } catch {
    Message.error(t('approvals.workItems.loadFailed'))
  } finally {
    loading.value = false
  }
}

const toggle = (id: string) => {
  expandedId.value = expandedId.value === id ? '' : id
}

const resume = async (item: WorkItem) => {
  actionId.value = item.id
  try {
    await resumeWorkItem(item.id)
    Message.success(t('approvals.workItems.resumeOk'))
    await load()
  } catch (error: any) {
    Message.error(error?.message || t('approvals.workItems.actionFailed'))
  } finally {
    actionId.value = ''
  }
}

const cancel = async (item: WorkItem) => {
  actionId.value = item.id
  try {
    await cancelWorkItem(item.id, t('approvals.workItems.cancelReason'))
    Message.success(t('approvals.workItems.cancelOk'))
    await load()
  } catch (error: any) {
    Message.error(error?.message || t('approvals.workItems.actionFailed'))
  } finally {
    actionId.value = ''
  }
}

onMounted(load)
</script>
