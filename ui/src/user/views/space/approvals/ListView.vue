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
      <a-tab-pane key="work_items" :title="t('approvals.tabs.workItems')" />
      <a-tab-pane key="proactive" :title="t('approvals.tabs.proactive')" />
      <a-tab-pane key="confirmed" :title="t('approvals.tabs.confirmed')" />
      <a-tab-pane key="cancelled" :title="t('approvals.tabs.cancelled')" />
      <a-tab-pane key="all" :title="t('approvals.tabs.all')" />
    </a-tabs>

    <WorkItemsPanel v-if="activeStatus === 'work_items'" />

    <!-- 主动性设置：智能调节 + 三档 + 静默时段（宽屏一行，窄屏自动换行） -->
    <div
      v-if="activeStatus === 'proactive'"
      class="flex flex-col gap-2 rounded-xl border border-border-c/60 bg-surface/60 px-4 py-3"
    >
      <div class="flex flex-wrap items-center gap-x-6 gap-y-2">
        <div class="flex items-center gap-2">
          <span class="text-xs text-muted">
            {{ t('approvals.proactiveFeed.autoAdjust') }}
          </span>
          <a-switch v-model="autoAdjust" size="small" @change="saveAutoAdjust" />
        </div>

        <div class="flex items-center gap-2">
          <span class="text-xs text-muted">
            {{ t('approvals.proactiveFeed.levelTitle') }}
          </span>
          <a-radio-group
            v-model="proactivityLevel"
            type="button"
            size="mini"
            :loading="proactivitySaving"
            :disabled="autoAdjust"
            @change="saveProactivityLevel"
          >
            <a-radio value="results_only">
              {{ t('approvals.proactiveFeed.levels.resultsOnly') }}
            </a-radio>
            <a-radio value="opportunities">
              {{ t('approvals.proactiveFeed.levels.opportunities') }}
            </a-radio>
            <a-radio value="autonomous">
              {{ t('approvals.proactiveFeed.levels.autonomous') }}
            </a-radio>
          </a-radio-group>
        </div>

        <div class="flex items-center gap-1.5">
          <span class="text-xs text-muted">
            {{ t('approvals.proactiveFeed.quietHours') }}
          </span>
          <a-select
            v-model="quietStart"
            size="mini"
            style="width: 102px"
            :disabled="autoAdjust"
            @change="saveQuietHours"
          >
            <a-option v-for="h in HOURS" :key="`s-${h}`" :value="h">
              {{ String(h).padStart(2, '0') }}:00
            </a-option>
          </a-select>
          <span class="text-xs text-subtle">—</span>
          <a-select
            v-model="quietEnd"
            size="mini"
            style="width: 102px"
            :disabled="autoAdjust"
            @change="saveQuietHours"
          >
            <a-option v-for="h in HOURS" :key="`e-${h}`" :value="h">
              {{ String(h).padStart(2, '0') }}:00
            </a-option>
          </a-select>
        </div>
      </div>

      <div
        v-if="proactiveStats && proactiveStats.total > 0"
        class="text-xs text-subtle"
      >
        {{ t('approvals.proactiveFeed.statsLine', {
          days: proactiveStats.days,
          total: proactiveStats.total,
          shown: proactiveStats.shown,
        }) }}
      </div>
      <div class="flex flex-wrap items-center gap-x-1 text-xs text-subtle">
        <span>{{ levelDescription }}</span>
        <span v-if="trustStats && (trustStats.useful || trustStats.not_useful)">
          · {{ t('approvals.proactiveFeed.trustSummary', {
            useful: trustStats.useful,
            notUseful: trustStats.not_useful,
          }) }}
        </span>
        <span v-if="autoAdjust">
          · {{ activeReason || t('approvals.proactiveFeed.autoAdjustHint') }}
        </span>
        <span v-else>
          · {{ t('approvals.proactiveFeed.quietHoursHint') }}
        </span>
      </div>
    </div>

    <!-- 行动授权与撤销（B-7）：只展示后果，不展示任何工具清单 -->
    <div
      v-if="activeStatus === 'proactive'"
      class="flex flex-col gap-2 rounded-xl border border-border-c/60 bg-surface/60 px-4 py-3"
    >
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs text-muted">{{ t('approvals.actionGrants.title') }}</span>
        <span class="text-[11px] text-subtle">{{ t('approvals.actionGrants.hint') }}</span>
      </div>
      <div class="flex flex-wrap items-center gap-x-6 gap-y-2">
        <label
          v-for="key in GRANT_ITEMS"
          :key="key"
          class="flex items-center gap-2"
        >
          <span class="text-xs text-muted">
            {{ t(`approvals.actionGrants.items.${key}`) }}
          </span>
          <a-switch
            :model-value="actionGrants[key]"
            size="small"
            :loading="grantSaving === key"
            :disabled="key === 'spend_money'"
            @change="(value) => saveGrant(key, Boolean(value))"
          />
        </label>
      </div>
      <p class="text-[11px] text-subtle">
        {{ t('approvals.actionGrants.moneyLocked') }}
      </p>

      <div
        v-if="toolGrants.length"
        class="flex flex-wrap items-center gap-2 border-t border-border-c/50 pt-2"
      >
        <span class="text-xs text-muted">
          {{ t('approvals.actionGrants.remembered') }}
        </span>
        <span
          v-for="grant in toolGrants"
          :key="grant.tool_name"
          class="inline-flex items-center gap-1 rounded-full bg-surface-2 px-2 py-0.5 text-[11px] text-text-2"
        >
          {{ consequenceLabel(grant.consequence) }}
          <button
            type="button"
            class="text-subtle hover:text-danger"
            :title="t('approvals.actionGrants.revokeHint')"
            @click="revokeGrant(grant.tool_name)"
          >
            ×
          </button>
        </span>
      </div>

      <div
        v-if="undoEntry"
        class="flex flex-wrap items-center gap-2 border-t border-border-c/50 pt-2"
      >
        <span class="text-xs text-muted">
          {{ t('approvals.actionGrants.undoPrefix') }}{{ undoEntry.summary }}
        </span>
        <AppButton
          variant="text"
          size="small"
          :loading="undoSaving"
          @click="doUndo"
        >
          {{ t('approvals.actionGrants.undo') }}
        </AppButton>
      </div>
    </div>

    <a-spin :loading="loading" class="w-full">
      <!-- 小钰动态：类型筛选 / 全部已读 / 未处理已处理 -->
      <div
        v-if="activeStatus === 'proactive'"
        class="mb-2 flex flex-wrap items-center justify-between gap-2"
      >
        <a-select v-model="feedKind" size="mini" class="w-[150px]" @change="onFeedKindChange">
          <a-option value="">{{ t('approvals.proactiveFeed.feedKindAll') }}</a-option>
          <a-option v-for="kind in FEED_KINDS" :key="kind" :value="kind">
            {{ kindLabel(kind) }}
          </a-option>
        </a-select>
        <div class="flex items-center gap-2">
          <AppButton
            variant="text"
            size="small"
            :title="t('approvals.proactiveFeed.markAllReadHint')"
            @click="markAllRead"
          >
            {{ t('approvals.proactiveFeed.markAllRead') }}
          </AppButton>
          <a-radio-group
            v-model="feedScope"
            type="button"
            size="mini"
            @change="onFeedScopeChange"
          >
            <a-radio value="pending">
              {{ t('approvals.proactiveFeed.scope.pending') }}
            </a-radio>
            <a-radio value="processed">
              {{ t('approvals.proactiveFeed.scope.processed') }}
            </a-radio>
          </a-radio-group>
        </div>
      </div>
      <!-- 长期目标：用户可见入口（P1-7） -->
      <div
        v-if="activeStatus === 'proactive' && goals.length"
        class="mb-3 rounded-xl border border-border-c/60 bg-surface/60 px-4 py-3"
      >
        <div class="mb-2 flex items-center justify-between">
          <span class="text-sm font-medium text-text">
            {{ t('approvals.proactiveFeed.goalsTitle') }}
          </span>
          <span class="text-xs text-muted">
            {{ t('approvals.proactiveFeed.goalsCount', { count: goals.length }) }}
          </span>
        </div>
        <div class="flex flex-col gap-1.5">
          <button
            v-for="goal in goals.slice(0, 3)"
            :key="goal.id"
            type="button"
            class="flex w-full items-center justify-between gap-3 text-left text-sm hover:opacity-80"
            @click="openGoal(goal)"
          >
            <span class="truncate text-text">{{ goal.title }}</span>
            <span class="shrink-0 text-xs text-subtle">
              {{ formatNaiveUtcIso(goal.last_progress_at || goal.created_at).slice(0, 10) }}
            </span>
          </button>
        </div>
      </div>

      <AppModal
        v-model:visible="feedDetailVisible"
        :title="t('approvals.proactiveFeed.feedDetailTitle')"
        hide-footer
        width="560px"
      >
        <div v-if="feedDetail" class="flex flex-col gap-3 text-sm">
          <div class="flex flex-wrap items-center gap-2">
            <span class="font-medium text-text">{{ feedDetail.title }}</span>
            <AppTag variant="info">{{ kindLabel(feedDetail.kind) }}</AppTag>
          </div>
          <!-- 主动式动态的 summary 可能来自 Agent 回答，按 Markdown 渲染；reason 为系统短文案保持纯文本 -->
          <MarkdownContent :content="feedDetail.summary" variant="compact" class="text-text-2" />
          <div>
            <div class="text-xs text-subtle">
              {{ t('approvals.proactiveFeed.feedDetailReason') }}
            </div>
            <p class="text-text-2">{{ feedDetail.reason }}</p>
          </div>
          <div class="flex flex-wrap gap-4 text-xs text-subtle">
            <span>{{ t('approvals.proactiveFeed.feedDetailTime') }}: {{ formatNaiveUtcIso(feedDetail.created_at) }}</span>
            <span v-if="feedDetail.payload?.decision">
              {{ t('approvals.proactiveFeed.feedDetailDecision') }}: {{ feedDetail.payload.decision }}
            </span>
          </div>
          <div class="flex justify-end gap-2 border-t border-border-c/50 pt-3">
            <AppButton variant="text" size="small" @click="dismissFromDetail">
              {{ t('approvals.proactiveFeed.gotIt') }}
            </AppButton>
          </div>
        </div>
      </AppModal>

      <AppModal
        v-model:visible="goalModalVisible"
        :title="goalDetail?.title || ''"
        :confirm-text="t('approvals.proactiveFeed.goalSaveProgress')"
        :loading="goalSaving"
        @confirm="saveGoalProgress"
      >
        <div v-if="goalDetail" class="flex flex-col gap-3">
          <div class="flex flex-wrap items-center gap-2 text-xs text-muted">
            <AppTag variant="info">{{ goalStatusLabel(goalDetail.status) }}</AppTag>
            <span v-if="goalDetail.target_date">
              {{ t('approvals.proactiveFeed.goalTargetDate', { date: goalDetail.target_date }) }}
            </span>
          </div>
          <PlainTextBlock
            v-if="goalDetail.description && !goalDetail.progress.length"
            :content="goalDetail.description"
            class="text-sm text-text-2"
          />
          <div v-if="goalDetail.progress.length" class="flex flex-col gap-1.5">
            <div
              v-for="entry in goalDetail.progress"
              :key="`${entry.date}-${entry.note}`"
              class="flex gap-2 text-sm"
            >
              <span class="shrink-0 text-xs text-subtle">{{ entry.date }}</span>
              <span class="text-text-2">{{ entry.note }}</span>
            </div>
          </div>
          <p v-else class="text-xs text-subtle">
            {{ t('approvals.proactiveFeed.goalNoProgress') }}
          </p>
          <a-input
            v-model="goalProgressNote"
            :placeholder="t('approvals.proactiveFeed.goalProgressPlaceholder')"
          />
        </div>
      </AppModal>

      <!-- 小钰动态（N1）：主动产出的统一着陆面，每条带「为什么找你」 -->
      <div v-if="activeStatus === 'proactive'" class="flex flex-col gap-3">
        <AppEmpty
          v-if="!feedItems.length"
          :title="t('approvals.proactiveFeed.empty')"
          :hint="t('approvals.proactiveFeed.emptyHint')"
        />
        <AppCard
          v-for="item in feedItems"
          :key="item.id"
          variant="outline"
          padding="medium"
          actions-visible="always"
        >
          <template #title>
            <div class="flex flex-wrap items-center gap-2">
              <button
                type="button"
                class="text-left font-medium text-primary hover:underline"
                @click="openItem(item)"
              >
                {{ item.title }}
              </button>
              <AppTag :variant="item.priority === 'high' ? 'warning' : 'info'">
                {{ kindLabel(item.kind) }}
              </AppTag>
            </div>
          </template>
          <MarkdownContent :content="item.summary" variant="compact" class="text-sm text-text-2" />
          <p class="mt-1 text-xs text-subtle">{{ item.reason }}</p>
          <template #actions>
            <AppButton variant="text" size="small" @click="openFeedDetail(item)">
              {{ t('approvals.proactiveFeed.detail') }}
            </AppButton>
            <AppButton variant="text" size="small" @click="sendFeedFeedback(item, 'useful')">
              {{ t('approvals.proactiveFeed.useful') }}
            </AppButton>
            <AppButton
              variant="text"
              size="small"
              status="danger"
              @click="sendFeedFeedback(item, 'not_useful')"
            >
              {{ t('approvals.proactiveFeed.notUseful') }}
            </AppButton>
            <AppButton variant="text" size="small" @click="dismissFeedItem(item)">
              {{ t('approvals.proactiveFeed.gotIt') }}
            </AppButton>
          </template>
        </AppCard>
      </div>

      <template v-else>
        <!-- 小钰需要你决定（决策内核 confirm 类） -->
        <div
          v-if="activeStatus === 'pending' && actionItems.length"
          class="mb-3 flex flex-col gap-2"
        >
          <div class="text-sm font-medium text-text">
            {{ t('approvals.proactiveFeed.actionTitle') }}
          </div>
          <AppCard
            v-for="item in actionItems"
            :key="item.id"
            variant="outline"
            padding="medium"
            actions-visible="always"
          >
            <template #title>
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-medium text-primary">{{ item.title }}</span>
                <AppTag variant="warning">
                  {{ t('approvals.proactiveFeed.needDecision') }}
                </AppTag>
              </div>
            </template>
            <MarkdownContent :content="item.summary" variant="compact" class="text-sm text-text-2" />
            <p class="mt-1 text-xs text-subtle">{{ item.reason }}</p>
            <template #actions>
              <AppButton size="small" @click="openItem(item)">
                {{ t('approvals.proactiveFeed.goHandle') }}
              </AppButton>
              <AppButton variant="text" size="small" @click="markActionDone(item)">
                {{ t('approvals.proactiveFeed.gotIt') }}
              </AppButton>
            </template>
          </AppCard>
        </div>

        <AppEmpty
          v-if="!items.length && !(activeStatus === 'pending' && actionItems.length)"
          :title="activeStatus === 'pending' ? t('approvals.emptyPending') : t('approvals.emptyHistory')"
          :hint="activeStatus === 'pending' ? t('approvals.emptyHint') : ''"
        />

      <div v-if="items.length" class="flex flex-col gap-3">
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
              <span class="font-medium text-primary">{{ toolLabel(item.tool_name) }}</span>
              <AppTag :variant="riskVariant(item.risk_level)">{{ riskLabel(item.risk_level) }}</AppTag>
              <AppTag v-if="item.status !== 'pending'" :variant="statusVariant(item.status)">
                {{ statusLabel(item.status) }}
              </AppTag>
              <AppTag v-if="item.id === highlightedId" variant="warning">
                {{ t('approvals.highlightHint') }}
              </AppTag>
            </div>
          </template>

          <!-- 执行摘要由 Agent 生成，按 Markdown 渲染；回退到 reason 时也保持换行语义 -->
          <MarkdownContent
            v-if="item.execution_summary || item.reason"
            :content="item.execution_summary || item.reason"
            variant="compact"
            class="text-sm text-primary"
          />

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
              <label
                v-if="item.grantable"
                class="flex items-center gap-1 text-xs text-muted"
              >
                <input v-model="rememberGrants[item.id]" type="checkbox" />
                <span>{{ t('approvals.rememberGrant') }}</span>
              </label>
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
      </template>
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
      :target="cancelTarget ? toolLabel(cancelTarget.tool_name) : ''"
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
import { formatNaiveUtcIso } from '@/shared/utils/time-formatter'
import { Message, Notification } from '@arco-design/web-vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppModal from '@/shared/components/AppModal.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'
import WorkItemsPanel from '@/user/views/space/approvals/WorkItemsPanel.vue'
import { usePagination } from '@/shared/hooks/use-pagination'
import {
  getSmsNotifyPreference,
  getToolConfirmations,
  postToolConfirmationCancel,
  confirmToolConfirmation,
  updateSmsNotifyPreference,
} from '@/shared/services/tool-confirmation'
import type { ToolConfirmation } from '@/shared/models/tool-confirmation'
import {
  feedbackProactiveFeed,
  dismissProactiveFeed,
  getProactiveSettings,
  getProactiveStats,
  getProactiveTrustStats,
  markAllFeedRead,
  listProactiveFeed,
  markProactiveFeedRead,
  updateProactiveSettings,
  type ProactiveFeedItem,
  type ProactivityLevel,
} from '@/shared/services/proactive-feed'
import {
  addGoalProgress,
  getGoal,
  listGoals,
  type UserGoalDetail,
  type UserGoalItem,
} from '@/user/services/goals'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'
import PlainTextBlock from '@/shared/components/markdown/PlainTextBlock.vue'
import {
  useProactiveFeedWebSocket,
  type ProactiveFeedNotification,
} from '@/shared/hooks/use-proactive-feed-websocket'
import {
  getActionGrants,
  getCurrentUndo,
  listToolGrants,
  revokeToolGrant,
  undoLastAction,
  updateActionGrants,
  type ActionConsequence,
  type ActionGrants,
  type ToolGrant,
  type UndoEntry,
} from '@/user/services/action-grants'
import { useProactiveUnread } from '@/shared/hooks/use-proactive-unread'
import { proactiveKindI18nKey } from '@/shared/views/proactive-feed-display'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()

const items = ref<ToolConfirmation[]>([])
const feedItems = ref<ProactiveFeedItem[]>([])
const actionItems = ref<ProactiveFeedItem[]>([])
const proactivityLevel = ref<ProactivityLevel>('results_only')
const quietStart = ref(22)
const quietEnd = ref(8)
const autoAdjust = ref(true)
const feedScope = ref<'pending' | 'processed'>('pending')
const feedKind = ref('')
const FEED_KINDS = [
  'schedule_result',
  'task_failed',
  'goal_stalled',
  'quota_low',
  'device_offline',
  'membership_expiring',
  'storage_quota',
  'storage_recycle_auto_purge',
  'document_failed',
  'user_model_suggestion',
  'insight',
  'system',
]
const feedDetail = ref<ProactiveFeedItem | null>(null)
const feedDetailVisible = ref(false)
const trustStats = ref<{ days: number; useful: number; not_useful: number } | null>(null)
const proactiveStats = ref<{ days: number; total: number; shown: number } | null>(null)
const goals = ref<UserGoalItem[]>([])
const goalDetail = ref<UserGoalDetail | null>(null)
const goalModalVisible = ref(false)
const goalProgressNote = ref('')
const goalSaving = ref(false)
const activeProfile = ref<{
  days: number
  samples: number
  active_hours: number[]
  quiet_hours: { start: number; end: number } | null
} | null>(null)
const HOURS = Array.from({ length: 24 }, (_, i) => i)
const proactivitySaving = ref(false)
const loading = ref(false)
const actionGrants = ref<ActionGrants>({
  read: true,
  write_local: true,
  external_send: false,
  spend_money: false,
  delete: false,
  spend_money_locked: true,
})
const grantSaving = ref('')
const toolGrants = ref<ToolGrant[]>([])
const undoEntry = ref<UndoEntry | null>(null)
const undoSaving = ref(false)
const GRANT_ITEMS: ActionConsequence[] = [
  'read',
  'write_local',
  'external_send',
  'spend_money',
  'delete',
]
const actionId = ref('')
const highlightedId = ref('')
const page = ref(1)
const pageSize = ref(20)
const total = ref(0)
const proactiveFeedSocket = useProactiveFeedWebSocket()
const {
  unreadCount: proactiveUnread,
  refresh: refreshUnreadCount,
  decrement: decrementUnreadCount,
} = useProactiveUnread()

type StatusTab = 'pending' | 'work_items' | 'proactive' | 'confirmed' | 'cancelled' | 'all'
const activeStatus = ref<StatusTab>('pending')
const tabTouched = ref(false)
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
    if (activeStatus.value === 'proactive') {
      const result = await listProactiveFeed({
        page: page.value,
        page_size: pageSize.value,
        scope: feedScope.value,
        kind: feedKind.value || undefined,
      })
      feedItems.value = result.data.list
      total.value = result.data.total
      items.value = []
      actionItems.value = []
      return
    }
    feedItems.value = []
    if (activeStatus.value === 'work_items') {
      items.value = []
      actionItems.value = []
      total.value = 0
      return
    }
    if (activeStatus.value === 'pending') {
      const [result, actions] = await Promise.all([
        getToolConfirmations({
          status: statusParam.value,
          current_page: page.value,
          page_size: pageSize.value,
        }),
        listProactiveFeed({ page: 1, page_size: 5, scope: 'action' }),
      ])
      items.value = result.items
      total.value = result.total
      actionItems.value = actions.data.list
      return
    }
    actionItems.value = []
    const result = await getToolConfirmations({
      status: statusParam.value,
      current_page: page.value,
      page_size: pageSize.value,
    })
    items.value = result.items
    total.value = result.total
  } catch {
    Message.error(
      activeStatus.value === 'proactive'
        ? t('approvals.proactiveFeed.loadFailed')
        : t('approvals.loadFailed'),
    )
  } finally {
    loading.value = false
  }
}

const handleProactiveFeedNotification = (
  notification: ProactiveFeedNotification,
) => {
  if (!notification?.id) return
  // 列表已打开时直接刷新，未打开时只提示，避免强制跳页打断用户。
  if (activeStatus.value === 'proactive') {
    void load()
  }
  // 未读 +1 由侧栏的订阅统一负责（同一事件会有两个 socket 订阅，避免重复计数）。
  void loadProactivitySettings()
  const content = [
    notification.summary,
    notification.reason,
    notification.requires_ack
      ? t('approvals.proactiveFeed.realtimeAttention')
      : '',
  ]
    .filter(Boolean)
    .join('\n')
  if (notification.requires_ack) {
    // L3 强触达：常驻提示，用户主动关闭即视为已确认。
    Notification.warning({
      title: notification.title,
      content,
      duration: 0,
      closable: true,
    })
    return
  }
  Notification.info({ title: notification.title, content, duration: 6000 })
}

const loadActionGrants = async () => {
  try {
    const resp = await getActionGrants()
    actionGrants.value = resp.data
  } catch {
    // 授权读取失败保持默认值：默认即最保守（对外/删除需确认）
  }
  await loadToolGrants()
}

const loadToolGrants = async () => {
  try {
    const resp = await listToolGrants()
    toolGrants.value = resp.data?.list || []
  } catch {
    toolGrants.value = []
  }
}

const consequenceLabel = (value: string) => {
  const allowed = GRANT_ITEMS as string[]
  return allowed.includes(value)
    ? t(`approvals.actionGrants.items.${value}`)
    : t('approvals.actionGrants.unknownConsequence')
}

const revokeGrant = async (toolName: string) => {
  try {
    await revokeToolGrant(toolName)
    toolGrants.value = toolGrants.value.filter((item) => item.tool_name !== toolName)
    Message.success(t('approvals.actionGrants.revoked'))
  } catch {
    Message.error(t('approvals.actionGrants.saveFailed'))
  }
}

const saveGrant = async (key: ActionConsequence, value: boolean) => {
  const previous = actionGrants.value[key]
  actionGrants.value = { ...actionGrants.value, [key]: value }
  grantSaving.value = key
  try {
    const resp = await updateActionGrants({ [key]: value })
    actionGrants.value = resp.data
    Message.success(t('approvals.actionGrants.saved'))
  } catch {
    actionGrants.value = { ...actionGrants.value, [key]: previous }
    Message.error(t('approvals.actionGrants.saveFailed'))
  } finally {
    grantSaving.value = ''
  }
}

const loadUndo = async () => {
  try {
    const resp = await getCurrentUndo()
    undoEntry.value = resp.data
  } catch {
    undoEntry.value = null
  }
}

const doUndo = async () => {
  if (!undoEntry.value) return
  undoSaving.value = true
  try {
    const resp = await undoLastAction()
    if (resp.data.ok) {
      // 带上被撤销条目的摘要：只说「已撤销」用户无法判断撤的是哪一条
      // （2026-12-10 实测：批量改两个定时任务时摘要极像，被误认为「没生效」）。
      const summary = resp.data.entry?.summary
      Message.success(
        summary
          ? t('approvals.actionGrants.undoDoneWith', { summary })
          : t('approvals.actionGrants.undoDone'),
      )
    } else {
      Message.warning(resp.data.reason || t('approvals.actionGrants.undoFailed'))
    }
    undoEntry.value = null
    await load()
  } catch {
    Message.error(t('approvals.actionGrants.undoFailed'))
  } finally {
    undoSaving.value = false
  }
}

const loadGoals = async () => {
  try {
    const resp = await listGoals({ status: 'active', limit: 5 })
    goals.value = resp.data.list || []
  } catch {
    goals.value = []
  }
}

const openGoalById = async (goalId: string) => {
  goalModalVisible.value = true
  goalProgressNote.value = ''
  try {
    const resp = await getGoal(goalId)
    goalDetail.value = resp.data
  } catch {
    goalDetail.value = null
    Message.error(t('approvals.proactiveFeed.goalLoadFailed'))
  }
}

const openGoal = async (goal: UserGoalItem) => {
  await openGoalById(goal.id)
}

const saveGoalProgress = async () => {
  if (!goalDetail.value || !goalProgressNote.value.trim()) return
  goalSaving.value = true
  try {
    await addGoalProgress(goalDetail.value.id, goalProgressNote.value.trim())
    const resp = await getGoal(goalDetail.value.id)
    goalDetail.value = resp.data
    goalProgressNote.value = ''
    await loadGoals()
    Message.success(t('approvals.proactiveFeed.goalProgressSaved'))
  } catch {
    Message.error(t('approvals.proactiveFeed.feedbackFailed'))
  } finally {
    goalSaving.value = false
  }
}

const goalStatusLabel = (status: string) => {
  const key = {
    active: 'active',
    paused: 'paused',
    completed: 'completed',
    archived: 'archived',
  }[status]
  return key
    ? t(`approvals.proactiveFeed.goalStatuses.${key}`)
    : status
}

const loadProactivitySettings = async () => {
  try {
    const [resp, trust, stats] = await Promise.all([
      getProactiveSettings(),
      getProactiveTrustStats(30).catch(() => null),
      getProactiveStats(7).catch(() => null),
    ])
    proactiveStats.value = stats?.data
      ? { days: stats.data.days, total: stats.data.total, shown: stats.data.shown }
      : null
    trustStats.value = trust?.data
      ? { days: trust.data.days, useful: trust.data.useful, not_useful: trust.data.not_useful }
      : null
    proactivityLevel.value = resp.data.level
    quietStart.value = resp.data.quiet_hours.start
    quietEnd.value = resp.data.quiet_hours.end
    autoAdjust.value = resp.data.auto_adjust !== false
    activeProfile.value = resp.data.active_profile || null
    const browserTz = Intl.DateTimeFormat().resolvedOptions().timeZone
    if (browserTz && resp.data.timezone && resp.data.timezone !== browserTz) {
      try {
        await updateProactiveSettings({ timezone: browserTz })
      } catch {
        // 时区同步失败不影响设置展示
      }
    }
  } catch {
    // 读取失败保持默认档位（只报结果），不影响审批主流程
  }
}

const saveProactivityLevel = async () => {
  proactivitySaving.value = true
  try {
    const resp = await updateProactiveSettings({ level: proactivityLevel.value })
    proactivityLevel.value = resp.data.level
    Message.success(t('approvals.proactiveFeed.levelSaved'))
  } catch {
    Message.error(t('approvals.proactiveFeed.levelSaveFailed'))
  } finally {
    proactivitySaving.value = false
  }
}

const activeReason = computed(() => {
  const profile = activeProfile.value
  if (!profile || !profile.active_hours.length) return ''
  const start = profile.active_hours[0]
  const end = profile.active_hours[profile.active_hours.length - 1]
  return t('approvals.proactiveFeed.activeReason', {
    samples: profile.samples,
    start: String(start).padStart(2, '0'),
    end: String(end).padStart(2, '0'),
  })
})

const levelDescription = computed(() => {
  const suffix = {
    results_only: 'resultsOnlyDesc',
    opportunities: 'opportunitiesDesc',
    autonomous: 'autonomousDesc',
  }[proactivityLevel.value]
  return t(`approvals.proactiveFeed.levels.${suffix}`)
})

const TOOL_NAME_I18N: Record<string, string> = {
  proactive_action: 'proactiveAction',
  os_workspace_scope: 'workspaceScope',
  os_system_control: 'systemControl',
  os_disk_cleanup: 'diskCleanup',
  memory_remove: 'deleteMemory',
  send_email: 'sendEmail',
  send_sms: 'sendSms',
  platform_publish: 'publish',
  purge_recycle_bin_item: 'purge',
  account_change_email: 'changeEmail',
  account_change_password: 'changePassword',
  computer_action: 'computerAction',
  browser_action: 'browserAction',
}

const toolLabel = (name: string) => {
  const key = TOOL_NAME_I18N[name]
  return key ? t(`approvals.toolNames.${key}`) : name
}

const kindLabel = (kind: string) => {
  const key = proactiveKindI18nKey(kind)
  return key ? t(`approvals.proactiveFeed.kinds.${key}`) : kind
}

const saveAutoAdjust = async () => {
  proactivitySaving.value = true
  try {
    const resp = await updateProactiveSettings({ auto_adjust: autoAdjust.value })
    autoAdjust.value = resp.data.auto_adjust !== false
    if (autoAdjust.value) await loadProactivitySettings()
    Message.success(t('approvals.proactiveFeed.levelSaved'))
  } catch {
    autoAdjust.value = !autoAdjust.value
    Message.error(t('approvals.proactiveFeed.levelSaveFailed'))
  } finally {
    proactivitySaving.value = false
  }
}

const saveQuietHours = async () => {
  proactivitySaving.value = true
  try {
    const resp = await updateProactiveSettings({
      quiet_hours: { start: quietStart.value, end: quietEnd.value },
    })
    quietStart.value = resp.data.quiet_hours.start
    quietEnd.value = resp.data.quiet_hours.end
    Message.success(t('approvals.proactiveFeed.levelSaved'))
  } catch {
    Message.error(t('approvals.proactiveFeed.levelSaveFailed'))
  } finally {
    proactivitySaving.value = false
  }
}

const openItem = async (item: ProactiveFeedItem) => {
  if (item.status === 'unread') {
    try {
      await markProactiveFeedRead(item.id)
      item.status = 'read'
      decrementUnreadCount()
    } catch {
      // 标记已读失败不打断跳转
    }
  }
  const payload = item.payload || {}
  const taskId = String(payload.task_id || '')
  if (taskId) {
    router.push({
      path: `/schedules/runs/${taskId}`,
      query: { name: String(payload.task_name || '') },
    })
    return
  }
  // 没有任务可跳时，按事件类型给出真实去处；都没有就打开详情，
  // 避免「去处理」点了什么都不发生（历史缺陷）。
  if (item.kind === 'goal_stalled' && payload.goal_id) {
    await openGoalById(String(payload.goal_id))
    return
  }
  if (item.kind === 'membership_expiring' || item.kind === 'quota_low') {
    router.push('/membership')
    return
  }
  if (item.kind === 'storage_quota') {
    router.push('/files')
    return
  }
  if (item.kind === 'storage_recycle_auto_purge') {
    router.push('/recycle-bin')
    return
  }
  if (item.kind === 'document_failed') {
    router.push('/my-knowledge')
    return
  }
  openFeedDetail(item)
}

const markActionDone = async (item: ProactiveFeedItem) => {
  try {
    // 必须落 dismissed：只标已读会让条目在刷新后重新回到待办（历史缺陷）
    await dismissProactiveFeed(item.id)
    actionItems.value = actionItems.value.filter((entry) => entry.id !== item.id)
    feedItems.value = feedItems.value.filter((entry) => entry.id !== item.id)
    void refreshUnreadCount()
  } catch {
    Message.error(t('approvals.proactiveFeed.feedbackFailed'))
  }
}

const dismissFeedItem = async (item: ProactiveFeedItem) => {
  try {
    await dismissProactiveFeed(item.id)
    feedItems.value = feedItems.value.filter((entry) => entry.id !== item.id)
    total.value = Math.max(total.value - 1, 0)
    void refreshUnreadCount()
    Message.success(t('approvals.proactiveFeed.dismissed'))
  } catch {
    Message.error(t('approvals.proactiveFeed.feedbackFailed'))
  }
}

const dismissFromDetail = async () => {
  const item = feedDetail.value
  feedDetailVisible.value = false
  if (item) await dismissFeedItem(item)
}

const onFeedScopeChange = () => {
  resetPage()
  void load()
}

const onFeedKindChange = () => {
  resetPage()
  void load()
}

const markAllRead = async () => {
  try {
    const resp = await markAllFeedRead(feedKind.value || undefined)
    Message.success(
      t('approvals.proactiveFeed.allReadDone', { count: resp.data.updated }),
    )
    await load()
    void refreshUnreadCount()
  } catch {
    Message.error(t('approvals.proactiveFeed.feedbackFailed'))
  }
}

const openFeedDetail = (item: ProactiveFeedItem) => {
  feedDetail.value = item
  feedDetailVisible.value = true
}

const sendFeedFeedback = async (
  item: ProactiveFeedItem,
  action: 'useful' | 'not_useful',
) => {
  try {
    await feedbackProactiveFeed(item.id, action)
    feedItems.value = feedItems.value.filter((entry) => entry.id !== item.id)
    total.value = Math.max(total.value - 1, 0)
    Message.success(
      action === 'useful'
        ? t('approvals.proactiveFeed.feedbackUseful')
        : t('approvals.proactiveFeed.feedbackNotUseful'),
    )
    void refreshUnreadCount()
  } catch {
    Message.error(t('approvals.proactiveFeed.feedbackFailed'))
  }
}

const { onPageChange, onPageSizeChange, resetPage } = usePagination({
  page,
  pageSize,
  total,
  reload: load,
})

const onTabChange = (key: string | number) => {
  // Arco Tabs 的 change 回调触发时 v-model 可能尚未更新，
  // 必须先显式写入，否则 load() 会读到旧页签并请求错接口。
  tabTouched.value = true
  activeStatus.value = key as StatusTab
  resetPage()
  void load()
}

/* ---------------- 待处理自动刷新（15s 起，无变化退到 60s；隐藏暂停由基座处理） ---------------- */
const refreshSignature = () =>
  `${total.value}|${items.value.length}|${feedItems.value.length}|${actionItems.value.length}`
const pendingPoller = createAdaptivePolling({
  run: async () => {
    if (activeStatus.value !== 'pending' || loading.value) return false
    const before = refreshSignature()
    await load()
    return refreshSignature() !== before
  },
  activeMs: 15_000,
  idleMs: 60_000,
  idleAfter: 4,
})
const startAutoRefresh = () => {
  pendingPoller.start()
}
const stopAutoRefresh = () => {
  pendingPoller.stop()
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
// 后端 datetime 是 naive UTC ISO：moment(raw) 会按本地时区解析（偏 8 小时）。
// 统一走 formatNaiveUtcIso（按 UTC 解析 + 统一展示口径）。
const formatTime = (raw: string) => formatNaiveUtcIso(raw) || '-'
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

const rememberGrants = ref<Record<string, boolean>>({})

const confirm = async (item: ToolConfirmation) => {
  actionId.value = item.id
  try {
    // 统一入口已内置成功提示，避免双重 toast
    await confirmToolConfirmation(item.id, Boolean(rememberGrants.value[item.id]))
    removeItem(item.id)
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

onMounted(async () => {
  // 推送深链：/approvals?confirmation_id=<id> 时高亮对应卡片
  const q = String(route.query.confirmation_id || '').trim()
  if (q) highlightedId.value = q
  void loadProactivitySettings()
  void loadGoals()
  await load()
  await refreshUnreadCount()
  // 角标来自小钰动态未读；待处理为空而动态有未读时，首次进入直接展示动态，
  // 避免「侧栏角标 1、页面空」让用户以为数据丢了。
  if (
    !tabTouched.value &&
    activeStatus.value === 'pending' &&
    total.value === 0 &&
    proactiveUnread.value > 0
  ) {
    activeStatus.value = 'proactive'
    resetPage()
    await load()
  }
  void loadSmsNotify()
  void loadActionGrants()
  void loadUndo()
  proactiveFeedSocket.subscribeToNotifications(handleProactiveFeedNotification)
  startAutoRefresh()
})

onBeforeUnmount(() => {
  proactiveFeedSocket.disconnect()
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
