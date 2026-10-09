<template>
  <div class="mx-auto flex w-full max-w-4xl flex-col gap-4 px-4 py-6">
    <header class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-lg font-semibold text-primary">{{ t('approvals.title') }}</h1>
        <p class="mt-1 text-sm text-muted">{{ t('approvals.subtitle') }}</p>
      </div>
      <a-button size="small" :loading="loading" @click="load">{{ t('approvals.refresh') }}</a-button>
    </header>

    <a-spin :loading="loading" class="w-full">
      <div v-if="!items.length" class="rounded-lg border border-dashed border-[var(--color-border)] p-8 text-center">
        <p class="text-sm font-medium text-primary">{{ t('approvals.empty') }}</p>
        <p class="mt-1 text-xs text-muted">{{ t('approvals.emptyHint') }}</p>
      </div>

      <div v-else class="flex flex-col gap-3">
        <article
          v-for="item in items"
          :key="item.id"
          class="flex flex-col gap-3 rounded-lg border border-[var(--color-border)] bg-[var(--color-bg-2)] p-4"
          :class="{ 'border-amber-400 ring-1 ring-amber-200': item.id === highlightedId }"
          :data-confirmation-id="item.id"
        >
          <div class="flex flex-wrap items-center gap-2">
            <icon-check-circle class="shrink-0 text-muted" />
            <span class="font-medium text-primary">{{ item.tool_name }}</span>
            <a-tag :color="riskColor(item.risk_level)" size="small">{{ riskLabel(item.risk_level) }}</a-tag>
            <a-tag v-if="item.id === highlightedId" size="small" color="orange">
              {{ t('approvals.highlightHint') }}
            </a-tag>
          </div>

          <p v-if="item.execution_summary || item.reason" class="text-sm text-primary">
            {{ item.execution_summary || item.reason }}
          </p>

          <div class="flex flex-wrap gap-x-6 gap-y-1 text-xs text-muted">
            <span>{{ t('approvals.createdAt') }}: {{ item.created_at }}</span>
            <span v-if="item.expires_at">{{ t('approvals.expiresAt') }}: {{ item.expires_at }}</span>
            <span v-if="item.conversation_id">{{ t('approvals.conversation') }}: {{ item.conversation_id }}</span>
          </div>

          <div class="flex flex-wrap gap-2">
            <a-button size="small" type="primary" :loading="actionId === item.id" @click="confirm(item)">
              {{ t('approvals.confirm') }}
            </a-button>
            <a-popconfirm :content="t('approvals.cancel')" @ok="cancel(item)">
              <a-button size="small" status="danger" :loading="actionId === item.id">
                {{ t('approvals.cancel') }}
              </a-button>
            </a-popconfirm>
          </div>
        </article>
      </div>
    </a-spin>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import {
  getToolConfirmations,
  postToolConfirmationCancel,
  postToolConfirmationConfirm,
} from '@/services/tool-confirmation'
import type { ToolConfirmation } from '@/models/tool-confirmation'

const { t } = useI18n()
const route = useRoute()

const items = ref<ToolConfirmation[]>([])
const loading = ref(false)
const actionId = ref('')
const highlightedId = ref('')

const load = async () => {
  loading.value = true
  try {
    const resp = await getToolConfirmations('pending')
    items.value = resp.data || []
  } catch {
    Message.error(t('approvals.loadFailed'))
  } finally {
    loading.value = false
  }
}

const riskLabel = (risk: string) => {
  if (risk === 'sensitive') return t('approvals.riskSensitive')
  if (risk === 'medium') return t('approvals.riskMedium')
  return t('approvals.riskHigh')
}

const riskColor = (risk: string) => {
  if (risk === 'sensitive') return 'red'
  if (risk === 'medium') return 'orange'
  return 'orangered'
}

const removeItem = (id: string) => {
  items.value = items.value.filter((item) => item.id !== id)
}

const confirm = async (item: ToolConfirmation) => {
  actionId.value = item.id
  try {
    await postToolConfirmationConfirm(item.id)
    removeItem(item.id)
    Message.success(t('approvals.confirmed'))
  } catch {
    Message.error(t('approvals.actionFailed'))
  } finally {
    actionId.value = ''
  }
}

const cancel = async (item: ToolConfirmation) => {
  actionId.value = item.id
  try {
    await postToolConfirmationCancel(item.id)
    removeItem(item.id)
    Message.success(t('approvals.cancelled'))
  } catch {
    Message.error(t('approvals.actionFailed'))
  } finally {
    actionId.value = ''
  }
}

onMounted(async () => {
  // 推送深链：/approvals?confirmation_id=… → 高亮对应待审批（列表仍以服务端为准）
  const queryId = route.query.confirmation_id
  if (typeof queryId === 'string') highlightedId.value = queryId
  await load()
})
</script>
