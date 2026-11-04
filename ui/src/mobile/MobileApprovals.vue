<template>
  <div class="m-page">
    <header class="m-page__head">
      <button
        v-if="nav === 'drawer'"
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.shell.openNav')"
        @click="openDrawer?.()"
      >
        <icon-menu />
      </button>
      <h1 class="m-page__title">{{ t('mobile.approvals.title') }}</h1>
      <button
        type="button"
        class="m-iconbtn"
        :aria-label="t('mobile.common.refresh')"
        @click="load"
      >
        <icon-refresh />
      </button>
    </header>

    <!-- 待处理 / 小钰动态：移动端用分段控件，避免 Arco Tabs 在小屏的换行与 change 时序问题 -->
    <div class="m-seg" role="tablist">
      <button
        type="button"
        role="tab"
        class="m-seg__item"
        :class="{ 'is-on': activeTab === 'pending' }"
        :aria-selected="activeTab === 'pending'"
        @click="switchTab('pending')"
      >
        {{ t('mobile.approvals.tabPending') }}
        <span v-if="pendingTotal > 0" class="m-seg__badge">{{
          pendingTotal > 99 ? '99+' : pendingTotal
        }}</span>
      </button>
      <button
        type="button"
        role="tab"
        class="m-seg__item"
        :class="{ 'is-on': activeTab === 'feed' }"
        :aria-selected="activeTab === 'feed'"
        @click="switchTab('feed')"
      >
        {{ t('mobile.approvals.tabFeed') }}
        <span v-if="proactiveUnread > 0" class="m-seg__badge">{{
          proactiveUnread > 99 ? '99+' : proactiveUnread
        }}</span>
      </button>
    </div>

    <p v-if="loading" class="m-state">{{ t('mobile.common.loading') }}</p>

    <template v-else-if="activeTab === 'pending'">
      <!-- 小钰需要你决定：决策内核 confirm 类，先给结论再给动作 -->
      <template v-if="actionItems.length">
        <h2 class="m-sectitle">{{ t('mobile.approvals.actionSection') }}</h2>
        <article
          v-for="item in actionItems"
          :key="`action-${item.id}`"
          class="m-card m-card--action"
        >
          <div class="m-card__head">
            <span class="m-card__title">{{ item.title }}</span>
            <AppTag variant="warning">{{ t('approvals.proactiveFeed.needDecision') }}</AppTag>
          </div>
          <MarkdownContent :content="item.summary" variant="compact" class="m-card__markdown" />
          <p v-if="item.reason" class="m-card__reason">{{ item.reason }}</p>
          <div class="m-card__actions">
            <AppButton size="small" @click="openAction(item)">
              {{ t('approvals.proactiveFeed.goHandle') }}
            </AppButton>
            <AppButton variant="text" size="small" @click="markActionDone(item)">
              {{ t('approvals.proactiveFeed.gotIt') }}
            </AppButton>
          </div>
        </article>
      </template>

      <!-- 普通工具审批：执行摘要 + 风险 + 可展开详情 + 确认/取消 -->
      <template v-if="pendingItems.length">
        <h2 class="m-sectitle">{{ t('mobile.approvals.pendingSection') }}</h2>
        <article v-for="item in pendingItems" :key="item.id" class="m-card">
          <div class="m-card__head">
            <span class="m-card__title">{{ toolLabel(item.tool_name) }}</span>
            <AppTag :variant="riskVariant(item.risk_level)">{{
              riskLabel(item.risk_level)
            }}</AppTag>
          </div>
          <MarkdownContent
            v-if="item.execution_summary || item.reason"
            :content="item.execution_summary || item.reason"
            variant="compact"
            class="m-card__markdown"
          />

          <button
            v-if="hasDetails(item)"
            type="button"
            class="m-card__toggle"
            :aria-expanded="showDetails.has(item.id)"
            @click="toggleDetails(item.id)"
          >
            {{
              showDetails.has(item.id) ? t('mobile.approvals.hideDetails') : t('approvals.details')
            }}
          </button>
          <div v-if="showDetails.has(item.id)" class="m-card__details">
            <div
              v-if="item.tool_input && Object.keys(item.tool_input).length"
              class="m-card__detailrow"
            >
              <span class="m-card__label">{{ t('approvals.toolInput') }}</span>
              <pre class="m-card__pre">{{ prettyInput(item.tool_input) }}</pre>
            </div>
            <div v-if="item.target_system" class="m-card__detailrow">
              <span class="m-card__label">{{ t('approvals.targetSystem') }}</span>
              <span class="m-card__value">{{ item.target_system }}</span>
            </div>
            <div v-if="item.impact_scope" class="m-card__detailrow">
              <span class="m-card__label">{{ t('approvals.impactScope') }}</span>
              <span class="m-card__value">{{ item.impact_scope }}</span>
            </div>
            <div v-if="item.rollback_strategy" class="m-card__detailrow">
              <span class="m-card__label">{{ t('approvals.rollbackStrategy') }}</span>
              <span class="m-card__value">{{ item.rollback_strategy }}</span>
            </div>
          </div>

          <div class="m-card__meta">
            <span>{{ formatTime(item.created_at) }}</span>
            <button
              v-if="item.conversation_id"
              type="button"
              class="m-card__link"
              @click="openConversation(item.conversation_id)"
            >
              {{ t('approvals.gotoConversation') }}
            </button>
          </div>

          <label v-if="item.grantable" class="m-card__remember">
            <input
              type="checkbox"
              :checked="remembered.has(item.id)"
              @change="toggleRemember(item.id, ($event.target as HTMLInputElement).checked)"
            />
            <span>{{ t('approvals.rememberGrant') }}</span>
          </label>

          <div class="m-card__actions">
            <AppButton
              variant="text"
              status="danger"
              size="small"
              :disabled="actionId === item.id"
              @click="askCancel(item)"
            >
              {{ t('approvals.cancel') }}
            </AppButton>
            <AppButton size="small" :loading="actionId === item.id" @click="confirm(item)">
              {{ t('approvals.confirm') }}
            </AppButton>
          </div>
        </article>
      </template>

      <div
        v-if="loadError && !pendingItems.length && !actionItems.length"
        class="m-empty"
        role="alert"
      >
        <icon-exclamation-circle class="m-empty__icon" />
        <p class="m-empty__title">{{ t('approvals.loadFailed') }}</p>
        <p class="m-empty__hint">{{ t('mobile.approvals.loadFailedHint') }}</p>
        <AppButton size="small" @click="load">{{ t('mobile.approvals.loadRetry') }}</AppButton>
      </div>
      <div v-else-if="!pendingItems.length && !actionItems.length" class="m-empty">
        <icon-check-circle class="m-empty__icon" />
        <p class="m-empty__title">{{ t('mobile.approvals.emptyPending') }}</p>
        <p class="m-empty__hint">{{ t('mobile.approvals.emptyPendingHint') }}</p>
      </div>
    </template>

    <template v-else>
      <div class="m-feed-toolbar">
        <div class="m-seg m-seg--small">
          <button
            type="button"
            class="m-seg__item"
            :class="{ 'is-on': feedScope === 'pending' }"
            @click="switchFeedScope('pending')"
          >
            {{ t('approvals.proactiveFeed.scope.pending') }}
          </button>
          <button
            type="button"
            class="m-seg__item"
            :class="{ 'is-on': feedScope === 'processed' }"
            @click="switchFeedScope('processed')"
          >
            {{ t('approvals.proactiveFeed.scope.processed') }}
          </button>
        </div>
        <AppButton variant="text" size="small" @click="markAllRead">
          {{ t('approvals.proactiveFeed.markAllRead') }}
        </AppButton>
      </div>

      <article
        v-for="item in feedItems"
        :key="`feed-${item.id}`"
        class="m-card m-card--feed"
        :class="{ 'is-unread': item.status === 'unread' }"
      >
        <div class="m-card__head">
          <span class="m-card__title">
            <span v-if="item.status === 'unread'" class="m-unread-dot" aria-hidden="true" />
            {{ item.title }}
          </span>
          <AppTag variant="info">{{ kindLabel(item.kind) }}</AppTag>
        </div>
        <MarkdownContent :content="item.summary" variant="compact" class="m-card__markdown" />
        <p v-if="item.reason" class="m-card__reason">{{ item.reason }}</p>
        <div class="m-card__actions">
          <AppButton variant="text" size="small" @click="openFeedDetail(item)">
            {{ t('approvals.proactiveFeed.detail') }}
          </AppButton>
          <AppButton variant="text" size="small" @click="sendFeedback(item, 'useful')">
            {{ t('approvals.proactiveFeed.useful') }}
          </AppButton>
          <AppButton
            variant="text"
            status="danger"
            size="small"
            @click="sendFeedback(item, 'not_useful')"
          >
            {{ t('approvals.proactiveFeed.notUseful') }}
          </AppButton>
          <AppButton variant="text" size="small" @click="dismissFeed(item)">
            {{ t('approvals.proactiveFeed.gotIt') }}
          </AppButton>
        </div>
      </article>

      <div v-if="loadError && !feedItems.length" class="m-empty" role="alert">
        <icon-exclamation-circle class="m-empty__icon" />
        <p class="m-empty__title">{{ t('approvals.proactiveFeed.loadFailed') }}</p>
        <p class="m-empty__hint">{{ t('mobile.approvals.loadFailedHint') }}</p>
        <AppButton size="small" @click="load">{{ t('mobile.approvals.loadRetry') }}</AppButton>
      </div>
      <div v-else-if="!feedItems.length" class="m-empty">
        <icon-notification class="m-empty__icon" />
        <p class="m-empty__title">{{ t('approvals.proactiveFeed.empty') }}</p>
        <p class="m-empty__hint">{{ t('approvals.proactiveFeed.emptyHint') }}</p>
      </div>
    </template>

    <AppModal
      v-model:visible="feedDetailVisible"
      :title="t('approvals.proactiveFeed.feedDetailTitle')"
      hide-footer
      width="92vw"
    >
      <div v-if="feedDetail" class="m-feed-detail">
        <div class="m-card__head">
          <span class="m-card__title">{{ feedDetail.title }}</span>
          <AppTag variant="info">{{ kindLabel(feedDetail.kind) }}</AppTag>
        </div>
        <MarkdownContent :content="feedDetail.summary" variant="compact" class="m-card__markdown" />
        <div class="m-feed-detail__row">
          <span class="m-card__label">{{ t('approvals.proactiveFeed.feedDetailReason') }}</span>
          <span class="m-card__value">{{ feedDetail.reason }}</span>
        </div>
        <div class="m-feed-detail__row">
          <span class="m-card__label">{{ t('approvals.proactiveFeed.feedDetailTime') }}</span>
          <span class="m-card__value">{{ formatTime(feedDetail.created_at) }}</span>
        </div>
        <div class="m-card__actions m-feed-detail__actions">
          <AppButton variant="text" size="small" @click="dismissFeed(feedDetail)">
            {{ t('approvals.proactiveFeed.gotIt') }}
          </AppButton>
        </div>
      </div>
    </AppModal>

    <AppConfirmModal
      v-model:visible="cancelVisible"
      :title="t('mobile.approvals.cancelTitle')"
      :message="t('mobile.approvals.cancelHint')"
      :target="cancelTarget?.tool_name || ''"
      :confirm-text="t('approvals.cancel')"
      :loading="cancelling"
      @confirm="doCancel"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端审批中心（待处理 + 小钰动态）。
 *
 * 与桌面审批页共用同一批接口：
 * - 待处理：工具确认卡（`/tool-confirmations`）+ 决策内核 confirm 类动态
 *   （`/proactive-feed?scope=action`）；
 * - 小钰动态：`/proactive-feed`（未处理/已处理、已读、反馈、知道了）。
 *
 * 与桌面侧的差异只在布局：移动端用分段控件与纵向卡片，不搬「主动性设置 /
 * 行动授权 / 长期目标」这些管理面；这些仍在桌面审批页维护。
 */
import { inject, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppTag from '@/shared/components/AppTag.vue'
import AppModal from '@/shared/components/AppModal.vue'
import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import {
  getToolConfirmations,
  postToolConfirmationCancel,
  postToolConfirmationConfirm,
} from '@/shared/services/tool-confirmation'
import {
  dismissProactiveFeed,
  feedbackProactiveFeed,
  listProactiveFeed,
  markAllFeedRead,
  markProactiveFeedRead,
} from '@/shared/services/proactive-feed'
import type { ToolConfirmation } from '@/shared/models/tool-confirmation'
import type { ProactiveFeedItem } from '@/shared/services/proactive-feed'
import { proactiveKindI18nKey } from '@/shared/views/proactive-feed-display'
import { MOBILE_APPROVALS_REFRESH_EVENT, useMobileApprovalsLive } from './use-mobile-approvals-live'
import { MOBILE_SHELL_CONTEXT, useMobileShell } from './use-mobile-shell'

type ApprovalsTab = 'pending' | 'feed'

const { t } = useI18n()
const router = useRouter()
const context = inject(MOBILE_SHELL_CONTEXT, null)
const { nav } = useMobileShell()
const {
  pendingTotal,
  proactiveUnread,
  start,
  refreshAll,
  refreshProactiveUnread,
  decrementProactiveUnread,
} = useMobileApprovalsLive()

const activeTab = ref<ApprovalsTab>('pending')
const tabTouched = ref(false)
const pendingItems = ref<ToolConfirmation[]>([])
const actionItems = ref<ProactiveFeedItem[]>([])
const feedItems = ref<ProactiveFeedItem[]>([])
const feedScope = ref<'pending' | 'processed'>('pending')
const loading = ref(false)
// 加载失败时不能落到「暂无待处理」空态：那会让用户以为真的没有事项。
const loadError = ref(false)
const actionId = ref('')
const remembered = ref<Set<string>>(new Set())
const showDetails = ref<Set<string>>(new Set())
const cancelTarget = ref<ToolConfirmation | null>(null)
const cancelVisible = ref(false)
const cancelling = ref(false)
const feedDetail = ref<ProactiveFeedItem | null>(null)
const feedDetailVisible = ref(false)

const openDrawer = context?.openDrawer

const switchTab = (tab: ApprovalsTab) => {
  if (activeTab.value === tab) return
  tabTouched.value = true
  activeTab.value = tab
  void load()
}

const switchFeedScope = (scope: 'pending' | 'processed') => {
  if (feedScope.value === scope) return
  feedScope.value = scope
  void loadFeed()
}

const loadPending = async () => {
  const [confirmations, actions] = await Promise.all([
    getToolConfirmations({ status: 'pending', page_size: 50 }),
    listProactiveFeed({ page: 1, page_size: 20, scope: 'action' }),
  ])
  pendingItems.value = confirmations.items
  actionItems.value = actions.data.list
}

const loadFeed = async () => {
  const result = await listProactiveFeed({
    page: 1,
    page_size: 50,
    scope: feedScope.value,
  })
  feedItems.value = result.data.list
}

const load = async () => {
  loading.value = true
  loadError.value = false
  try {
    if (activeTab.value === 'pending') await loadPending()
    else await loadFeed()
    await refreshAll()
    // 底部角标来自小钰动态未读；若待处理为空，首次进入直接落到有内容的动态页，
    // 避免「角标 1、页面空」让用户以为数据丢了。
    if (
      !tabTouched.value &&
      activeTab.value === 'pending' &&
      pendingTotal.value === 0 &&
      proactiveUnread.value > 0
    ) {
      activeTab.value = 'feed'
      await loadFeed()
    }
  } catch {
    loadError.value = true
    Message.error(
      activeTab.value === 'pending'
        ? t('approvals.loadFailed')
        : t('approvals.proactiveFeed.loadFailed'),
    )
  } finally {
    loading.value = false
  }
}

const onRefreshEvent = () => {
  void load()
}

const toggleDetails = (id: string) => {
  const next = new Set(showDetails.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  showDetails.value = next
}

const toggleRemember = (id: string, checked: boolean) => {
  const next = new Set(remembered.value)
  if (checked) next.add(id)
  else next.delete(id)
  remembered.value = next
}

const removePending = (id: string) => {
  pendingItems.value = pendingItems.value.filter((item) => item.id !== id)
}

const confirm = async (item: ToolConfirmation) => {
  if (actionId.value) return
  actionId.value = item.id
  try {
    await postToolConfirmationConfirm(item.id, remembered.value.has(item.id))
    removePending(item.id)
    Message.success(t('approvals.confirmed'))
    await refreshAll()
  } catch {
    Message.error(t('approvals.actionFailed'))
  } finally {
    actionId.value = ''
  }
}

const askCancel = (item: ToolConfirmation) => {
  cancelTarget.value = item
  cancelVisible.value = true
}

const doCancel = async () => {
  const item = cancelTarget.value
  if (!item || cancelling.value) return
  cancelling.value = true
  try {
    await postToolConfirmationCancel(item.id)
    removePending(item.id)
    cancelVisible.value = false
    cancelTarget.value = null
    Message.success(t('approvals.cancelled'))
    await refreshAll()
  } catch {
    Message.error(t('approvals.actionFailed'))
  } finally {
    cancelling.value = false
  }
}

const openConversation = (conversationId: string) => {
  void router.push({ path: `/m/session/${conversationId}` })
}

const openAction = async (item: ProactiveFeedItem) => {
  if (item.status === 'unread') {
    try {
      await markProactiveFeedRead(item.id)
      item.status = 'read'
      decrementProactiveUnread()
    } catch {
      /* 标记已读失败不阻断跳转 */
    }
  }
  const conversationId = String(item.payload?.conversation_id || '').trim()
  if (conversationId) {
    openConversation(conversationId)
    return
  }
  feedDetail.value = item
  feedDetailVisible.value = true
}

const markActionDone = async (item: ProactiveFeedItem) => {
  try {
    await dismissProactiveFeed(item.id)
    actionItems.value = actionItems.value.filter((entry) => entry.id !== item.id)
    feedItems.value = feedItems.value.filter((entry) => entry.id !== item.id)
    await refreshProactiveUnread()
  } catch {
    Message.error(t('approvals.proactiveFeed.feedbackFailed'))
  }
}

const openFeedDetail = async (item: ProactiveFeedItem) => {
  if (item.status === 'unread') {
    try {
      await markProactiveFeedRead(item.id)
      item.status = 'read'
      decrementProactiveUnread()
    } catch {
      /* 标记已读失败不阻断查看 */
    }
  }
  feedDetail.value = item
  feedDetailVisible.value = true
}

const dismissFeed = async (item: ProactiveFeedItem) => {
  try {
    await dismissProactiveFeed(item.id)
    feedItems.value = feedItems.value.filter((entry) => entry.id !== item.id)
    actionItems.value = actionItems.value.filter((entry) => entry.id !== item.id)
    if (feedDetail.value?.id === item.id) feedDetailVisible.value = false
    await refreshProactiveUnread()
    Message.success(t('approvals.proactiveFeed.dismissed'))
  } catch {
    Message.error(t('approvals.proactiveFeed.feedbackFailed'))
  }
}

const sendFeedback = async (item: ProactiveFeedItem, action: 'useful' | 'not_useful') => {
  try {
    await feedbackProactiveFeed(item.id, action)
    feedItems.value = feedItems.value.filter((entry) => entry.id !== item.id)
    Message.success(
      action === 'useful'
        ? t('approvals.proactiveFeed.feedbackUseful')
        : t('approvals.proactiveFeed.feedbackNotUseful'),
    )
    await refreshProactiveUnread()
  } catch {
    Message.error(t('approvals.proactiveFeed.feedbackFailed'))
  }
}

const markAllRead = async () => {
  try {
    const resp = await markAllFeedRead()
    Message.success(t('approvals.proactiveFeed.allReadDone', { count: resp.data.updated }))
    await loadFeed()
    await refreshProactiveUnread()
  } catch {
    Message.error(t('approvals.proactiveFeed.feedbackFailed'))
  }
}

const toolLabel = (name: string) =>
  name === 'proactive_action' ? t('approvals.toolNames.proactiveAction') : name

const kindLabel = (kind: string) => {
  const key = proactiveKindI18nKey(kind)
  return key ? t(`approvals.proactiveFeed.kinds.${key}`) : kind
}

const riskVariant = (risk: string) => (risk === 'medium' ? 'warning' : 'danger')
const riskLabel = (risk: string) => {
  if (risk === 'sensitive') return t('approvals.riskSensitive')
  if (risk === 'medium') return t('approvals.riskMedium')
  return t('approvals.riskHigh')
}

const hasDetails = (item: ToolConfirmation) =>
  Boolean(
    (item.tool_input && Object.keys(item.tool_input).length) ||
    item.target_system ||
    item.impact_scope ||
    item.rollback_strategy,
  )

const prettyInput = (input: Record<string, unknown>) => {
  try {
    return JSON.stringify(input, null, 2)
  } catch {
    return String(input)
  }
}

const formatTime = (raw?: string | null) => (raw ? String(raw).slice(0, 16).replace('T', ' ') : '-')

onMounted(() => {
  start()
  window.addEventListener(MOBILE_APPROVALS_REFRESH_EVENT, onRefreshEvent)
  void load()
})

onUnmounted(() => {
  window.removeEventListener(MOBILE_APPROVALS_REFRESH_EVENT, onRefreshEvent)
})
</script>

<style scoped>
.m-page {
  min-height: 100%;
  display: flex;
  flex-direction: column;
  padding-bottom: 20px;
}
.m-page__head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px 6px;
}
.m-page__title {
  flex: 1;
  min-width: 0;
  font-size: 16px;
  font-weight: 500;
  margin: 0;
  padding-left: 2px;
}
.m-iconbtn {
  appearance: none;
  border: 1px solid transparent;
  background: transparent;
  color: var(--aicss-text-2);
  width: 34px;
  height: 34px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex: 0 0 auto;
}
.m-iconbtn:hover {
  background: var(--aicss-surface-2);
}

/* 分段控件 */
.m-seg {
  display: flex;
  gap: 4px;
  margin: 4px 12px 8px;
  padding: 3px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
  border-radius: 999px;
}
.m-seg--small {
  margin: 0;
}
.m-seg__item {
  appearance: none;
  flex: 1;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  border: none;
  background: transparent;
  color: var(--aicss-muted);
  font: inherit;
  font-size: 12.5px;
  padding: 6px 10px;
  border-radius: 999px;
  cursor: pointer;
  white-space: nowrap;
}
.m-seg__item.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-accent-text);
  box-shadow: var(--aicss-shadow-card);
}
.m-seg__badge {
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  border-radius: 999px;
  background: var(--aicss-accent);
  color: #fff;
  font-size: 10px;
  line-height: 16px;
  text-align: center;
}

.m-state {
  padding: 24px 16px;
  color: var(--aicss-muted);
  text-align: center;
}
.m-sectitle {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--aicss-muted);
  margin: 10px 16px 6px;
}

.m-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0 12px 8px;
  padding: 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  border-radius: var(--aicss-radius);
}
.m-card--action {
  border-color: color-mix(in srgb, var(--aicss-warning) 45%, var(--aicss-border));
}
.m-card--feed.is-unread {
  border-color: var(--aicss-accent);
}
.m-card__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}
.m-card__title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  color: var(--aicss-text);
  font-size: 14px;
  font-weight: 500;
  line-height: 1.4;
}
.m-card__markdown {
  font-size: 13px;
  color: var(--aicss-text-2);
}
.m-card__reason {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--aicss-subtle);
}
.m-card__toggle {
  appearance: none;
  align-self: flex-start;
  border: none;
  background: transparent;
  padding: 0;
  color: var(--aicss-accent-text);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.m-card__details {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface-2);
}
.m-card__detailrow {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.m-card__label {
  font-size: 11.5px;
  color: var(--aicss-subtle);
}
.m-card__value {
  font-size: 12.5px;
  color: var(--aicss-text-2);
  word-break: break-word;
}
.m-card__pre {
  margin: 0;
  max-height: 180px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
  font-size: 11.5px;
  color: var(--aicss-text-2);
}
.m-card__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  font-size: 11.5px;
  color: var(--aicss-subtle);
}
.m-card__link {
  appearance: none;
  border: none;
  background: transparent;
  padding: 0;
  color: var(--aicss-accent-text);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.m-card__remember {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--aicss-muted);
}
.m-card__remember input {
  accent-color: var(--aicss-accent);
}
.m-card__actions {
  display: flex;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 6px;
  padding-top: 2px;
}
.m-unread-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  background: var(--aicss-accent);
  flex: 0 0 auto;
}

.m-feed-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 0 12px 8px;
}
.m-feed-toolbar .m-seg {
  flex: 1;
}
.m-feed-detail {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.m-feed-detail__row {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.m-feed-detail__actions {
  justify-content: flex-end;
}

.m-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 44px 24px 20px;
  text-align: center;
  color: var(--aicss-muted);
}
.m-empty__icon {
  font-size: 30px;
  color: var(--aicss-subtle);
}
.m-empty__title {
  color: var(--aicss-text);
  margin: 6px 0 0;
}
.m-empty__hint {
  font-size: 12px;
  margin: 0;
  line-height: 1.6;
}
</style>
