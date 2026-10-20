<template>
  <AppPageScroll max-width="4xl" padding="md" gap="md">
    <header class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-lg font-semibold text-primary">{{ t('approvals.title') }}</h1>
        <p class="mt-1 text-sm text-muted">{{ t('approvals.subtitle') }}</p>
        <p v-if="activeStatus === 'pending'" class="mt-0.5 text-xs text-subtle">
          {{ t('approvals.autoRefreshHint') }}
        </p>
      </div>
      <div class="flex items-center gap-3">
        <label v-if="smsNotifyAvailable" class="flex items-center gap-1.5 text-xs text-muted">
          {{ t('approvals.smsNotify') }}
          <a-switch
            v-model="smsNotifyEnabled"
            size="small"
            :loading="smsNotifyLoading"
            :disabled="smsNotifySaving"
            @change="onSmsNotifyChange"
          />
        </label>
        <AppButton variant="secondary" size="small" :loading="loading" @click="load">
          {{ t('approvals.refresh') }}
        </AppButton>
      </div>
    </header>

    <!-- 状态标签页：待处理 / 已批准 / 已取消 / 全部 -->
    <a-tabs v-model:active-key="activeStatus" @change="onTabChange">
      <a-tab-pane key="pending" :title="t('approvals.tabs.pending')" />
      <a-tab-pane key="confirmed" :title="t('approvals.tabs.confirmed')" />
      <a-tab-pane key="cancelled" :title="t('approvals.tabs.cancelled')" />
      <a-tab-pane key="all" :title="t('approvals.tabs.all')" />
    </a-tabs>

    <a-spin :loading="loading" class="w-full">
      <AppEmpty
        v-if="!items.length"
        :title="activeStatus === 'pending' ? t('approvals.emptyPending') : t('approvals.emptyHistory')"
        :hint="activeStatus === 'pending' ? t('approvals.emptyHint') : ''"
      />

      <div v-else class="flex flex-col gap-3">
        <AppCard
          v-for="item in items"
          :key="item.id"
          variant="outline"
          padding="medium"
          actions-visible="always"
          :selected="item.id === highlightedId"
        >
          <template #title>
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-medium text-primary">{{ item.tool_name }}</span>
              <AppTag :variant="riskVariant(item.risk_level)">{{ riskLabel(item.risk_level) }}</AppTag>
              <AppTag v-if="item.status !== 'pending'" :variant="statusVariant(item.status)">
                {{ statusLabel(item.status) }}
              </AppTag>
              <AppTag v-if="item.id === highlightedId" variant="warning">
                {{ t('approvals.highlightHint') }}
              </AppTag>
            </div>
          </template>

          <p v-if="item.execution_summary || item.reason" class="text-sm text-primary">
            {{ item.execution_summary || item.reason }}
          </p>

          <!-- 执行详情：批准前供用户判断（参数 / 目标 / 影响 / 回滚 / 审计） -->
          <details v-if="hasDetails(item)" class="mt-2 rounded-md border border-border-c px-3 py-2">
            <summary class="cursor-pointer select-none text-xs font-medium text-muted">
              {{ t('approvals.details') }}
            </summary>
            <div class="mt-2 flex flex-col gap-2 text-xs">
              <div v-if="item.tool_input && Object.keys(item.tool_input).length">
                <div class="mb-1 font-medium text-subtle">{{ t('approvals.toolInput') }}</div>
                <pre class="max-h-48 overflow-auto whitespace-pre-wrap break-all rounded bg-surface-2 p-2 text-[11px] text-primary">{{ prettyInput(item.tool_input) }}</pre>
              </div>
              <dl class="grid grid-cols-1 gap-x-6 gap-y-1 sm:grid-cols-2">
                <div v-if="item.target_system" class="flex min-w-0 gap-1.5">
                  <dt class="shrink-0 text-subtle">{{ t('approvals.targetSystem') }}</dt>
                  <dd class="min-w-0 break-all text-primary">{{ item.target_system }}</dd>
                </div>
                <div v-if="item.target_environment" class="flex min-w-0 gap-1.5">
                  <dt class="shrink-0 text-subtle">{{ t('approvals.targetEnvironment') }}</dt>
                  <dd class="min-w-0 break-all text-primary">{{ item.target_environment }}</dd>
                </div>
                <div v-if="item.impact_scope" class="flex min-w-0 gap-1.5">
                  <dt class="shrink-0 text-subtle">{{ t('approvals.impactScope') }}</dt>
                  <dd class="min-w-0 break-all text-primary">{{ item.impact_scope }}</dd>
                </div>
                <div v-if="item.rollback_strategy" class="flex min-w-0 gap-1.5">
                  <dt class="shrink-0 text-subtle">{{ t('approvals.rollbackStrategy') }}</dt>
                  <dd class="min-w-0 break-all text-primary">{{ item.rollback_strategy }}</dd>
                </div>
                <div v-if="item.audit_hint" class="flex min-w-0 gap-1.5">
                  <dt class="shrink-0 text-subtle">{{ t('approvals.auditHint') }}</dt>
                  <dd class="min-w-0 break-all text-primary">{{ item.audit_hint }}</dd>
                </div>
                <div v-if="item.spent_credits" class="flex gap-1.5">
                  <dt class="shrink-0 text-subtle">{{ t('approvals.spentCredits') }}</dt>
                  <dd class="text-primary">{{ item.spent_credits }}</dd>
                </div>
              </dl>
            </div>
          </details>

          <div class="mt-2 flex flex-wrap items-center gap-x-6 gap-y-1 text-xs text-muted">
            <span>{{ t('approvals.createdAt') }}: {{ formatTime(item.created_at) }}</span>
            <span
              v-if="item.status === 'pending' && item.expires_at"
              :class="isExpiringSoon(item) ? 'font-medium text-danger' : ''"
            >
              {{ remainingText(item) }}
            </span>
            <button
              v-if="item.conversation_name"
              type="button"
              class="approval-link"
              @click="gotoConversation(item)"
            >
              {{ t('approvals.gotoConversation') }}: {{ item.conversation_name }}
            </button>
          </div>

          <template #actions>
            <template v-if="item.status === 'pending'">
              <AppButton
                variant="primary"
                size="small"
                :loading="actionId === item.id"
                @click="confirm(item)"
              >
                {{ t('approvals.confirm') }}
              </AppButton>
              <AppButton
                variant="danger"
                size="small"
                :loading="actionId === item.id"
                @click="askCancel(item)"
              >
                {{ t('approvals.cancel') }}
              </AppButton>
            </template>
          </template>
        </AppCard>
      </div>
    </a-spin>

    <AppPagination
      v-if="total > pageSize"
      :total="total"
      :current="page"
      :page-size="pageSize"
      @change="onPageChange"
      @page-size-change="onPageSizeChange"
    />

    <AppConfirmModal
      :visible="cancelTarget !== null"
      :title="t('approvals.cancel')"
      :message="t('approvals.cancelled')"
      :target="cancelTarget?.tool_name || ''"
      :confirm-text="t('approvals.cancel')"
      :loading="cancelLoading"
      confirm-variant="danger"
      @update:visible="(v: boolean) => !v && (cancelTarget = null)"
      @confirm="doCancel"
    />
  </AppPageScroll>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import moment from 'moment'
import { Message } from '@arco-design/web-vue'
import AppButton from '@/components/AppButton.vue'
import AppCard from '@/components/AppCard.vue'
import AppConfirmModal from '@/components/AppConfirmModal.vue'
import AppEmpty from '@/components/AppEmpty.vue'
import AppPagination from '@/components/AppPagination.vue'
import AppTag from '@/components/AppTag.vue'
import { usePagination } from '@/hooks/use-pagination'
import {
  getSmsNotifyPreference,
  getToolConfirmations,
  postToolConfirmationCancel,
  postToolConfirmationConfirm,
  updateSmsNotifyPreference,
} from '@/services/tool-confirmation'
import type { ToolConfirmation } from '@/models/tool-confirmation'
import AppPageScroll from '@/components/AppPageScroll.vue'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()

const items = ref<ToolConfirmation[]>([])
const loading = ref(false)
const actionId = ref('')
const highlightedId = ref('')
const page = ref(1)
const pageSize = ref(20)
const total = ref(0)

type StatusTab = 'pending' | 'confirmed' | 'cancelled' | 'all'
const activeStatus = ref<StatusTab>('pending')
const statusParam = computed(() =>
  activeStatus.value === 'all' ? undefined : activeStatus.value,
)

// ============ 短信通知开关（默认开启；变更即时落库，失败回滚） ============
// 通道未就绪（未配置通知模板）时开关整体不显示——「未配置即停机」，避免误导
const smsNotifyEnabled = ref(false)
const smsNotifyAvailable = ref(false)
const smsNotifyLoading = ref(true)
const smsNotifySaving = ref(false)

const loadSmsNotify = async () => {
  try {
    const pref = await getSmsNotifyPreference()
    smsNotifyEnabled.value = pref.enabled
    smsNotifyAvailable.value = pref.available
  } catch {
    smsNotifyAvailable.value = false
  } finally {
    smsNotifyLoading.value = false
  }
}

const onSmsNotifyChange = async (value: string | number | boolean) => {
  const enabled = Boolean(value)
  smsNotifySaving.value = true
  try {
    await updateSmsNotifyPreference(enabled)
    Message.success(enabled ? t('approvals.smsNotifyOn') : t('approvals.smsNotifyOff'))
  } catch {
    smsNotifyEnabled.value = !enabled
    Message.error(t('approvals.smsNotifyFailed'))
  } finally {
    smsNotifySaving.value = false
  }
}

const load = async () => {
  loading.value = true
  try {
    const result = await getToolConfirmations({
      status: statusParam.value,
      current_page: page.value,
      page_size: pageSize.value,
    })
    items.value = result.items
    total.value = result.total
  } catch {
    Message.error(t('approvals.loadFailed'))
  } finally {
    loading.value = false
  }
}

const { onPageChange, onPageSizeChange, resetPage } = usePagination({
  page,
  pageSize,
  total,
  reload: load,
})

const onTabChange = () => {
  resetPage()
  void load()
}

/* ---------------- 待处理自动刷新（15s；页面隐藏/非待处理页签时暂停） ---------------- */
let refreshTimer: number | undefined
const startAutoRefresh = () => {
  stopAutoRefresh()
  refreshTimer = window.setInterval(() => {
    if (
      document.visibilityState === 'visible' &&
      activeStatus.value === 'pending' &&
      !loading.value
    ) {
      void load()
    }
  }, 15000)
}
const stopAutoRefresh = () => {
  if (refreshTimer !== undefined) {
    window.clearInterval(refreshTimer)
    refreshTimer = undefined
  }
}

/* ---------------- 展示映射 ---------------- */
const riskVariant = (risk: string) => (risk === 'medium' ? 'warning' : 'danger')
const riskLabel = (risk: string) => {
  if (risk === 'sensitive') return t('approvals.riskSensitive')
  if (risk === 'medium') return t('approvals.riskMedium')
  return t('approvals.riskHigh')
}
const statusVariant = (status: string) => {
  if (status === 'confirmed') return 'success'
  if (status === 'cancelled') return 'neutral'
  return 'brand'
}
const statusLabel = (status: string) => {
  if (status === 'confirmed') return t('approvals.statusConfirmed')
  if (status === 'cancelled') return t('approvals.statusCancelled')
  return t('approvals.statusPending')
}

/* ---------------- 时间 ---------------- */
const formatTime = (raw: string) => (raw ? moment(raw).format('YYYY-MM-DD HH:mm') : '-')
const remainingMs = (item: ToolConfirmation) =>
  item.expires_at ? moment(item.expires_at).valueOf() - Date.now() : 0
const remainingText = (item: ToolConfirmation) => {
  const ms = remainingMs(item)
  if (ms <= 0) return t('approvals.expired')
  const mins = Math.max(Math.floor(ms / 60000), 1)
  if (mins >= 60) return t('approvals.expiresIn', { time: `${Math.floor(mins / 60)}h ${mins % 60}m` })
  return t('approvals.expiresIn', { time: `${mins}m` })
}
const isExpiringSoon = (item: ToolConfirmation) => {
  const ms = remainingMs(item)
  return ms > 0 && ms < 5 * 60 * 1000
}

/* ---------------- 执行详情 ---------------- */
const hasDetails = (item: ToolConfirmation) =>
  Boolean(
    (item.tool_input && Object.keys(item.tool_input).length) ||
      item.target_system ||
      item.target_environment ||
      item.impact_scope ||
      item.rollback_strategy ||
      item.audit_hint ||
      item.spent_credits,
  )
const prettyInput = (input: Record<string, unknown>) => {
  try {
    return JSON.stringify(input, null, 2)
  } catch {
    return String(input)
  }
}

const gotoConversation = (item: ToolConfirmation) => {
  if (!item.conversation_id) return
  void router.push({ path: '/home', query: { conversation_id: item.conversation_id } })
}

/* ---------------- 操作 ---------------- */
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

const cancelTarget = ref<ToolConfirmation | null>(null)
const cancelLoading = ref(false)
const askCancel = (item: ToolConfirmation) => {
  cancelTarget.value = item
}
const doCancel = async () => {
  const item = cancelTarget.value
  if (!item) return
  cancelLoading.value = true
  try {
    await postToolConfirmationCancel(item.id)
    removeItem(item.id)
    Message.success(t('approvals.cancelled'))
    cancelTarget.value = null
  } catch {
    Message.error(t('approvals.actionFailed'))
  } finally {
    cancelLoading.value = false
  }
}

onMounted(() => {
  // 推送深链：/approvals?confirmation_id=<id> 时高亮对应卡片
  const q = String(route.query.confirmation_id || '').trim()
  if (q) highlightedId.value = q
  void load()
  void loadSmsNotify()
  startAutoRefresh()
})

onBeforeUnmount(() => {
  stopAutoRefresh()
})
</script>

<style scoped>
.approval-link {
  color: var(--aicss-accent-text);
  text-decoration: none;
  cursor: pointer;
}
.approval-link:hover {
  text-decoration: underline;
}
</style>
