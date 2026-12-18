<template>
  <div class="ios-page">
    <IosNavBar :title="t('mobile.membership.title')" back-to="/m/mine">
      <template #right>
        <button
          type="button"
          class="ios-nav__iconbtn"
          :aria-label="t('mobile.common.refresh')"
          :disabled="loading"
          @click="load"
        >
          <icon-refresh />
        </button>
      </template>
    </IosNavBar>

    <p v-if="loading && !summary" class="m-state">{{ t('mobile.common.loading') }}</p>

    <template v-else>
      <!-- 会员状态 + 算力余额 -->
      <section class="mm-hero">
        <div class="mm-hero__row">
          <span class="mm-hero__plan">{{ planName }}</span>
          <span class="mm-hero__credits">{{ creditBalance }}</span>
        </div>
        <span v-if="expireText" class="mm-hero__meta">{{ expireText }}</span>
        <span v-else class="mm-hero__meta">{{ t('mobile.membership.freeHint') }}</span>
      </section>

      <div class="ios-card mm-stats">
        <div class="mm-stat">
          <span class="mm-stat__label">{{ t('mobile.membership.permanentLabel') }}</span>
          <span class="mm-stat__value">{{ permanentCredits }}</span>
        </div>
        <div class="mm-stat">
          <span class="mm-stat__label">{{ t('mobile.membership.grantedLabel') }}</span>
          <span class="mm-stat__value">+{{ grantedCredits }}</span>
        </div>
        <div class="mm-stat">
          <span class="mm-stat__label">{{ t('mobile.membership.consumedLabel') }}</span>
          <span class="mm-stat__value">−{{ consumedCredits }}</span>
        </div>
      </div>

      <!-- 余额：可用/冻结（冻结为下级订单 7 天退款保障期内返佣） -->
      <div class="ios-card mm-balance">
        <div class="m2-row">
          <span class="m2-row__label">{{ t('mobile.membership.availableBalance') }}</span>
          <span class="m2-row__value">¥{{ Number(profile?.balance || 0).toFixed(2) }}</span>
        </div>
        <div class="m2-row">
          <span class="m2-row__label">{{ t('mobile.membership.frozenBalance') }}</span>
          <span class="m2-row__value">¥{{ Number(profile?.frozen_balance || 0).toFixed(2) }}</span>
        </div>
        <p class="mm-hint mm-balance__hint">{{ t('mobile.membership.frozenHint') }}</p>
      </div>

      <!-- 会员套餐 -->
      <div class="m-sectitle mm-sectitle">
        <span>{{ t('mobile.membership.plansTitle') }}</span>
        <span class="mm-sectitle__balance">
          {{ t('mobile.membership.balanceLabel') }} {{ balanceText }}
        </span>
      </div>
      <div v-if="!memberPlans.length" class="ios-card mm-empty">
        {{ t('mobile.membership.emptyPlans') }}
      </div>
      <div v-else class="ios-card">
        <button
          v-for="plan in memberPlans"
          :key="plan.id"
          type="button"
          class="m2-row m2-row--button mm-plan"
          :class="{ 'is-on': selectedPlanId === plan.id }"
          @click="selectedPlanId = plan.id"
        >
          <span class="mm-plan__main">
            <span class="mm-plan__name">{{ plan.name }}</span>
            <span class="mm-plan__meta">{{ planMeta(plan) }}</span>
          </span>
          <icon-check v-if="selectedPlanId === plan.id" class="mm-plan__check" />
          <span class="mm-plan__price">¥{{ plan.price }}</span>
        </button>
      </div>

      <div v-if="memberPlans.length" class="mm-buy">
        <div class="mm-pay">
          <button
            v-for="method in payMethods"
            :key="method.value"
            type="button"
            class="mm-chip"
            :class="{ 'is-on': purchaseMethod === method.value }"
            @click="purchaseMethod = method.value"
          >
            {{ method.label }}
          </button>
        </div>
        <button
          type="button"
          class="ios-btn ios-btn--filled ios-btn--block"
          :disabled="!canBuy"
          @click="buy"
        >
          {{ orderLoading ? t('mobile.membership.processing') : t('mobile.membership.buyNow') }}
        </button>
        <p v-if="insufficient" class="mm-hint">
          {{
            t('mobile.membership.insufficient', {
              balance: balanceText,
              price: selectedPlan ? `¥${selectedPlan.price}` : '',
            })
          }}
        </p>
      </div>

      <!-- 算力充值 -->
      <template v-if="balancePlans.length">
        <div class="m-sectitle mm-sectitle">
          <span>{{ t('mobile.membership.topupTitle') }}</span>
          <span class="mm-sectitle__balance">
            {{ t('mobile.membership.balanceLabel') }} {{ balanceText }}
          </span>
        </div>
        <div class="ios-card">
          <button
            v-for="plan in balancePlans"
            :key="plan.id"
            type="button"
            class="m2-row m2-row--button mm-plan"
            :class="{ 'is-on': selectedTopupId === plan.id }"
            @click="selectedTopupId = plan.id"
          >
            <span class="mm-plan__main">
              <span class="mm-plan__name">{{ plan.name }}</span>
              <span class="mm-plan__meta">{{ planMeta(plan) }}</span>
            </span>
            <icon-check v-if="selectedTopupId === plan.id" class="mm-plan__check" />
            <span class="mm-plan__price">¥{{ plan.price }}</span>
          </button>
        </div>
        <div class="mm-buy">
          <div class="mm-pay">
            <button
              v-for="method in payMethods"
              :key="method.value"
              type="button"
              class="mm-chip"
              :class="{ 'is-on': topupMethod === method.value }"
              @click="topupMethod = method.value"
            >
              {{ method.label }}
            </button>
          </div>
          <button
            type="button"
            class="ios-btn ios-btn--gray ios-btn--block"
            :disabled="!canTopup"
            @click="topup"
          >
            {{ orderLoading ? t('mobile.membership.processing') : t('mobile.membership.topupNow') }}
          </button>
        </div>
      </template>

      <!-- 存储扩容包 -->
      <template v-if="storagePlans.length">
        <div class="m-sectitle mm-sectitle">
          <span>{{ t('mobile.membership.storageTitle') }}</span>
        </div>
        <div class="ios-card">
          <button
            v-for="plan in storagePlans"
            :key="plan.id"
            type="button"
            class="m2-row m2-row--button mm-plan"
            :class="{ 'is-on': selectedStorageId === plan.id }"
            @click="selectedStorageId = plan.id"
          >
            <span class="mm-plan__main">
              <span class="mm-plan__name">{{ plan.name }}</span>
              <span class="mm-plan__meta">{{ t('mobile.membership.storageCapacity', { gb: plan.storage_quota_gb || 0 }) }}</span>
            </span>
            <icon-check v-if="selectedStorageId === plan.id" class="mm-plan__check" />
            <span class="mm-plan__price">¥{{ plan.price }}</span>
          </button>
        </div>
        <div class="mm-buy">
          <div class="mm-pay">
            <button
              v-for="method in payMethods"
              :key="method.value"
              type="button"
              class="mm-chip"
              :class="{ 'is-on': storageMethod === method.value }"
              @click="storageMethod = method.value"
            >
              {{ method.label }}
            </button>
          </div>
          <button
            type="button"
            class="ios-btn ios-btn--filled ios-btn--block"
            :disabled="!selectedStorageId || orderLoading"
            @click="buyStorage"
          >
            {{ orderLoading ? t('mobile.membership.processing') : t('mobile.membership.storageBuy') }}
          </button>
        </div>
      </template>

      <!-- 兑换码 -->
      <div class="m-sectitle">{{ t('mobile.membership.redeemTitle') }}</div>      <div class="ios-card mm-redeem">
        <input
          v-model="redeemDraft"
          class="mm-input"
          :placeholder="t('mobile.membership.redeemPlaceholder')"
          maxlength="64"
          @keyup.enter="redeem"
        />
        <button
          type="button"
          class="ios-btn ios-btn--filled"
          :disabled="!redeemDraft.trim() || redeeming"
          @click="redeem"
        >
          {{ t('mobile.membership.redeemAction') }}
        </button>
      </div>

      <!-- 算力流水 -->
      <div class="m-sectitle">{{ t('mobile.membership.creditFlowTitle') }}</div>
      <div class="ios-card">
        <p v-if="!creditList.length" class="mm-empty">{{ t('mobile.membership.creditFlowEmpty') }}</p>
        <div v-for="item in creditList" :key="item.id" class="m2-row">
          <span class="mm-plan__main">
            <span class="mm-plan__name">{{ creditTitle(item) }}</span>
            <span class="mm-plan__meta">{{ formatTime(item.created_at) }}</span>
          </span>
          <span class="mm-flow" :class="item.amount >= 0 ? 'is-in' : 'is-out'">
            {{ item.amount >= 0 ? '+' : '' }}{{ Number(item.amount).toLocaleString() }}
          </span>
        </div>
        <button
          v-if="creditList.length < creditTotal"
          type="button"
          class="m2-row m2-row--button mm-more"
          :disabled="creditLoading"
          @click="loadMoreCredits"
        >
          <span class="mm-more__label">
            {{ creditLoading ? t('mobile.membership.processing') : t('mobile.membership.loadMore') }}
          </span>
        </button>
      </div>

      <!-- 最近订单 -->
      <div class="m-sectitle">{{ t('mobile.membership.ordersTitle') }}</div>
      <div class="ios-card">
        <p v-if="!orders.length" class="mm-empty">{{ t('mobile.membership.ordersEmpty') }}</p>
        <div v-for="order in orders" :key="order.order_no" class="m2-row">
          <span class="mm-plan__main">
            <span class="mm-plan__name">{{ orderTitle(order) }}</span>
            <span class="mm-plan__meta">{{ formatTime(order.created_at) }}</span>
          </span>
          <span class="mm-order__right">
            <span class="mm-plan__price">¥{{ Number(order.amount).toFixed(2) }}</span>
            <span class="mm-order__status">{{ orderStatus(order.status) }}</span>
          </span>
          <button
            v-if="orderCanRefund(order)"
            type="button"
            class="ios-btn ios-btn--gray mm-mini"
            @click="openRefund(order)"
          >
            {{ t('mobile.membership.refundAction') }}
          </button>
          <span v-else-if="order.status === 'paid'" class="mm-order__status mm-mini">
            {{ t('mobile.membership.refundWindowExpired') }}
          </span>
        </div>
      </div>

      <!-- 退款预览与申请 -->
      <div v-if="refundOrder" class="ios-card mm-refund">
        <p class="mm-refund__title">{{ t('mobile.membership.refundPreviewTitle') }} · {{ refundOrder.order_no }}</p>
        <p v-if="refundLoading" class="mm-empty">{{ t('mobile.common.loading') }}</p>
        <template v-else-if="refundPreview">
          <div class="m2-row">
            <span class="m2-row__label">{{ t('mobile.membership.refundOrderAmount') }}</span>
            <span class="m2-row__value">¥{{ Number(refundPreview.order_amount).toFixed(2) }}</span>
          </div>
          <div class="m2-row">
            <span class="m2-row__label">{{ t('mobile.membership.refundConsumedCredits') }}</span>
            <span class="m2-row__value">{{ refundPreview.consumed_credits }}</span>
          </div>
          <div class="m2-row">
            <span class="m2-row__label">{{ t('mobile.membership.refundDeducted') }}</span>
            <span class="m2-row__value">-¥{{ Number(refundPreview.deducted_amount).toFixed(2) }}</span>
          </div>
          <div class="m2-row">
            <span class="m2-row__label">{{ t('mobile.membership.refundAmount') }}</span>
            <span class="m2-row__value">¥{{ Number(refundPreview.refund_amount).toFixed(2) }}</span>
          </div>
          <p class="mm-hint">
            {{ t('mobile.membership.refundRateHint', { rate: refundPreview.credits_per_yuan }) }}
          </p>
          <p v-if="refundPreview.refund_deadline" class="mm-hint">
            {{ t('mobile.membership.refundDeadline', { time: formatTime(refundPreview.refund_deadline) }) }}
          </p>
          <p v-if="!refundPreview.refundable" class="mm-hint">
            {{ refundPreview.not_refundable_reason === 'refund_window_expired'
              ? t('mobile.membership.refundWindowExpiredMessage')
              : t('mobile.membership.refundNotRefundable') }}
          </p>
          <template v-else>
            <input
              v-model="refundReason"
              class="mm-input"
              :placeholder="t('mobile.membership.refundReasonPlaceholder')"
              maxlength="1024"
            />
            <button
              type="button"
              class="ios-btn ios-btn--filled ios-btn--block"
              :disabled="refundSubmitting"
              @click="submitRefund"
            >
              {{ refundSubmitting ? t('mobile.membership.processing') : t('mobile.membership.refundAction') }}
            </button>
          </template>
        </template>
        <button
          v-if="!refundSubmitting"
          type="button"
          class="ios-btn ios-btn--gray ios-btn--block"
          @click="closeRefund"
        >
          {{ t('mobile.common.cancel') }}
        </button>
      </div>

      <!-- 退款记录 -->
      <div class="m-sectitle">{{ t('mobile.membership.refundsTitle') }}</div>
      <div class="ios-card">
        <p v-if="!refundRecords.length" class="mm-empty">{{ t('mobile.membership.refundsEmpty') }}</p>
        <div v-for="item in refundRecords" :key="item.id" class="m2-row">
          <span class="mm-plan__main">
            <span class="mm-plan__name">{{ item.order_no }}</span>
            <span class="mm-plan__meta">{{ t('mobile.membership.myRefundTag') }} · {{ formatTime(item.created_at) }}</span>
          </span>
          <span class="mm-order__right">
            <span class="mm-plan__price">¥{{ Number(item.refund_amount || item.amount || 0).toFixed(2) }}</span>
            <span class="mm-order__status">{{ refundStatus(item.status) }}</span>
          </span>
        </div>
      </div>

      <p class="mm-foot">
        {{ t('mobile.membership.footnote') }}
        <router-link to="/m/referral" class="mm-foot__link">{{ t('mobile.membership.withdrawEntry') }}</router-link>
      </p>
    </template>

    <!-- 在线支付收银台（H5 跳转 / 扫码 + 支付后轮询确认） -->
    <PaymentCheckoutModal
      v-model:visible="checkoutVisible"
      :payment="checkoutPayment"
      :order-no="checkoutOrderNo"
      @paid="onCheckoutPaid"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端会员中心（`/m/membership`）。
 *
 * 之前「我的 → 会员中心」直接跳桌面 `/membership`，会把用户带出移动壳、
 * 且没有返回入口。本页在移动壳内提供等价核心能力：
 * - 会员状态 / 算力余额 / 累计数据（`/membership/summary`、`/account/balance`）
 * - 会员套餐与算力充值下单（`/plans`、`/orders`，支持余额与在线支付）
 * - 兑换码（`/redeem-codes/redeem`）与最近订单（`/orders`）
 *
 * 提现与分销仍只在网页版维护，本页不提供入口（避免再次跳出移动端）。
 */
import { computed, onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'

import { getCreditTransactions, getMembershipSummary, redeemCode } from '@/shared/services/billing'
import { getBalanceProfile } from '@/shared/services/balance'
import {
  createOrder,
  createRefund,
  getRefundPreview,
  listOrders,
  listPaymentMethods,
  listPlans,
  listRefunds,
} from '@/shared/services/commerce'
import type {
  BalanceProfile,
  CommercePlan,
  PaymentMethod,
  PaymentParams,
  PurchaseOrder,
  RefundPreview,
  RefundRecord,
} from '@/shared/models/commerce'
import PaymentCheckoutModal from '@/shared/components/PaymentCheckoutModal.vue'
import type { CreditTransaction, MembershipSummary } from '@/shared/models/billing'
import { getErrorMessage } from '@/shared/utils/error'
import { IosNavBar } from './components/ios'

const { t } = useI18n()

const loading = ref(false)
const orderLoading = ref(false)
// 在线支付收银台（此前只提示「订单已创建」，用户无法完成支付）
const checkoutVisible = ref(false)
const checkoutPayment = ref<PaymentParams | null>(null)
const checkoutOrderNo = ref('')
const openCheckout = (params: PaymentParams | null, orderNo: string) => {
  if (!params) return
  checkoutPayment.value = params
  checkoutOrderNo.value = orderNo
  checkoutVisible.value = true
}
const onCheckoutPaid = async () => {
  Message.success(t('membership.status.payment.paid'))
  await load()
}
const redeeming = ref(false)

const summary = ref<MembershipSummary | null>(null)
const profile = ref<BalanceProfile | null>(null)
const plans = ref<CommercePlan[]>([])
const paymentMethods = ref<PaymentMethod[]>([])
const orders = ref<PurchaseOrder[]>([])
const creditList = ref<CreditTransaction[]>([])
const creditTotal = ref(0)
const creditPage = ref(0)
const creditLoading = ref(false)

const selectedPlanId = ref('')
const selectedTopupId = ref('')
const selectedStorageId = ref('')
const purchaseMethod = ref('balance')
const topupMethod = ref('balance')
const storageMethod = ref('balance')
const redeemDraft = ref('')

// 退款：订单行点「退款」→ 拉取折算预览 → 填原因提交；下方展示退款记录
const refundRecords = ref<RefundRecord[]>([])
const refundOrder = ref<PurchaseOrder | null>(null)
const refundPreview = ref<RefundPreview | null>(null)
const refundReason = ref('')
const refundLoading = ref(false)
const refundSubmitting = ref(false)

// 分类以 plan_type 为准（别用「非 balance」反推：credits 算力包会被误归进会员套餐）。
// 会员套餐只放 membership；balance（余额充值）+ credits（一次性算力包）都归「算力充值」；
// storage_addon 属网页端存储扩容，移动端不展示。
const memberPlans = computed(() => plans.value.filter((p) => p.plan_type === 'membership'))
const balancePlans = computed(() =>
  plans.value.filter((p) => p.plan_type === 'balance' || p.plan_type === 'credits'),
)
const storagePlans = computed(() => plans.value.filter((p) => p.plan_type === 'storage_addon'))

const payMethods = computed(() => {
  const list = [{ value: 'balance', label: t('mobile.membership.balancePay') }]
  for (const method of paymentMethods.value) {
    if (method.provider === 'balance') continue
    list.push({ value: method.provider, label: method.name })
  }
  return list
})

const planName = computed(() => {
  const membership = summary.value?.membership
  return membership?.is_active && membership.plan?.name
    ? membership.plan.name
    : t('mobile.membership.freeUser')
})

const formatNum = (value: number | null | undefined) =>
  Number(value || 0).toLocaleString()

const creditBalance = computed(() => formatNum(summary.value?.credit_account?.balance))
/** 账户余额（余额支付用的钱，单位元）——此前只参与「余额不足」判断但页面不展示 */
const balanceText = computed(() => `¥${Number(profile.value?.balance || 0).toFixed(2)}`)
const permanentCredits = computed(() => formatNum(profile.value?.permanent_credit ?? 0))
const grantedCredits = computed(() => formatNum(summary.value?.credit_account?.total_granted ?? 0))
const consumedCredits = computed(() => formatNum(summary.value?.credit_account?.total_consumed ?? 0))

const expireText = computed(() => {
  const expiresAt = summary.value?.membership?.expires_at
  if (!summary.value?.membership?.is_active || !expiresAt) return ''
  const date = new Date(expiresAt * 1000)
  return t('mobile.membership.expireAt', {
    date: `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`,
  })
})

const planMeta = (plan: CommercePlan) => {
  const parts: string[] = []
  if (plan.duration_days > 0) {
    parts.push(t('mobile.membership.days', { n: plan.duration_days }))
  }
  if (plan.grant_token_credits > 0) {
    parts.push(t('mobile.membership.grantCredits', { n: formatNum(plan.grant_token_credits) }))
  }
  return parts.join(' · ') || plan.description || ''
}

const selectedPlan = computed(() => plans.value.find((p) => p.id === selectedPlanId.value))

const insufficient = computed(
  () =>
    Boolean(selectedPlan.value) &&
    purchaseMethod.value === 'balance' &&
    Number(profile.value?.balance || 0) < Number(selectedPlan.value?.price || 0),
)

const canBuy = computed(
  () => Boolean(selectedPlanId.value) && !orderLoading.value && !insufficient.value,
)
const canTopup = computed(() => Boolean(selectedTopupId.value) && !orderLoading.value)

const formatTime = (value: number | null) => {
  if (!value) return '-'
  const date = new Date(value * 1000)
  return `${date.getMonth() + 1}-${String(date.getDate()).padStart(2, '0')} ${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

const creditTitle = (item: CreditTransaction) => {
  return item.description || t('mobile.membership.creditFlowFallback')
}

const orderTitle = (order: PurchaseOrder) => {
  const plan = plans.value.find((p) => p.id === order.plan_id)
  return plan?.name || t('mobile.membership.orderFallback')
}

const orderStatus = (status: string) => {
  const key = `mobile.membership.status.${status}`
  const label = t(key)
  return label === key ? status : label
}

const refundStatus = (status: string) => {
  const key = `mobile.membership.refundState.${status}`
  const label = t(key)
  return label === key ? status : label
}

const orderCanRefund = (order: PurchaseOrder) => {
  if (order.status !== 'paid') return false
  if (order.refund_deadline == null) return true
  return Math.floor(Date.now() / 1000) <= Number(order.refund_deadline)
}

const load = async () => {
  loading.value = true
  try {
    const [s, p, plansRes, methodsRes, ordersRes, creditRes, refundsRes] = await Promise.all([
      getMembershipSummary(),
      getBalanceProfile().catch(() => null),
      listPlans({ current_page: 1, page_size: 100, status: 'active' }).catch(() => ({ list: [] })),
      listPaymentMethods().catch(() => ({ list: [] })),
      listOrders({ current_page: 1, page_size: 5 }).catch(() => ({ list: [] })),
      getCreditTransactions({ page: 1, page_size: 10 }).catch(() => ({ list: [], total: 0, page: 1, page_size: 10 })),
      listRefunds({ current_page: 1, page_size: 5 }).catch(() => ({ list: [] })),
    ])
    summary.value = s
    profile.value = p
    plans.value = (plansRes.list || []) as CommercePlan[]
    paymentMethods.value = ((methodsRes as { list?: PaymentMethod[] }).list || []) as PaymentMethod[]
    orders.value = (ordersRes.list || []) as PurchaseOrder[]
    creditList.value = (creditRes.list || []) as CreditTransaction[]
    creditTotal.value = Number(creditRes.total || 0)
    creditPage.value = 1
    refundRecords.value = ((refundsRes as { list?: RefundRecord[] }).list || []) as RefundRecord[]

    if (!selectedPlanId.value && memberPlans.value.length) {
      // 默认选第一个付费套餐，避免「立即开通」默认落在 0 元体验卡上
      const paid = memberPlans.value.find((p) => Number(p.price) > 0)
      selectedPlanId.value = (paid || memberPlans.value[0]).id
    }
    if (!selectedTopupId.value && balancePlans.value.length) {
      selectedTopupId.value = balancePlans.value[0].id
    }
    if (!selectedStorageId.value && storagePlans.value.length) {
      selectedStorageId.value = storagePlans.value[0].id
    }
    if (!payMethods.value.some((m) => m.value === purchaseMethod.value)) {
      purchaseMethod.value = payMethods.value[0]?.value || 'balance'
    }
    if (!payMethods.value.some((m) => m.value === topupMethod.value)) {
      topupMethod.value = payMethods.value[0]?.value || 'balance'
    }
    if (!payMethods.value.some((m) => m.value === storageMethod.value)) {
      storageMethod.value = payMethods.value[0]?.value || 'balance'
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.membership.loadFailed')))
  } finally {
    loading.value = false
  }
}

const buy = async () => {
  if (!selectedPlanId.value || orderLoading.value) return
  orderLoading.value = true
  try {
    const result = await createOrder(selectedPlanId.value, purchaseMethod.value)
    if (purchaseMethod.value === 'balance' || !result?.payment_params) {
      Message.success(t('mobile.membership.purchaseSuccess'))
      await load()
      return
    }
    // 在线支付：订单此刻仍 pending，刷新看不到权益；由收银台 paid 回调刷新
    openCheckout(result.payment_params, result.order?.order_no || '')
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.membership.purchaseFailed')))
  } finally {
    orderLoading.value = false
  }
}

const topup = async () => {
  if (!selectedTopupId.value || orderLoading.value) return
  orderLoading.value = true
  try {
    const result = await createOrder(selectedTopupId.value, topupMethod.value)
    if (topupMethod.value === 'balance' || !result?.payment_params) {
      Message.success(t('mobile.membership.topupSuccess'))
      await load()
      return
    }
    openCheckout(result.payment_params, result.order?.order_no || '')
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.membership.topupFailed')))
  } finally {
    orderLoading.value = false
  }
}

const buyStorage = async () => {
  if (!selectedStorageId.value || orderLoading.value) return
  orderLoading.value = true
  try {
    const result = await createOrder(selectedStorageId.value, storageMethod.value)
    if (storageMethod.value === 'balance' || !result?.payment_params) {
      Message.success(t('mobile.membership.storageBuySuccess'))
      await load()
      return
    }
    openCheckout(result.payment_params, result.order?.order_no || '')
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.membership.storageBuyFailed')))
  } finally {
    orderLoading.value = false
  }
}

const openRefund = async (order: PurchaseOrder) => {
  refundOrder.value = order
  refundPreview.value = null
  refundReason.value = ''
  refundLoading.value = true
  try {
    refundPreview.value = await getRefundPreview(order.order_no)
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.membership.refundPreviewFailed')))
    refundOrder.value = null
  } finally {
    refundLoading.value = false
  }
}

const closeRefund = () => {
  refundOrder.value = null
  refundPreview.value = null
  refundReason.value = ''
}

const submitRefund = async () => {
  if (!refundOrder.value || refundSubmitting.value) return
  if (refundPreview.value && !refundPreview.value.refundable) {
    Message.warning(
      refundPreview.value.not_refundable_reason === 'refund_window_expired'
        ? t('mobile.membership.refundWindowExpiredMessage')
        : t('mobile.membership.refundNotRefundable'),
    )
    return
  }
  if (!refundReason.value.trim()) {
    Message.warning(t('mobile.membership.refundReasonRequired'))
    return
  }
  refundSubmitting.value = true
  try {
    await createRefund(refundOrder.value.order_no, refundReason.value.trim())
    Message.success(t('mobile.membership.refundSubmitted'))
    closeRefund()
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.membership.refundFailed')))
  } finally {
    refundSubmitting.value = false
  }
}

const redeem = async () => {
  const code = redeemDraft.value.trim()
  if (!code || redeeming.value) return
  redeeming.value = true
  try {
    await redeemCode(code)
    Message.success(t('mobile.membership.redeemSuccess'))
    redeemDraft.value = ''
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.membership.redeemFailed')))
  } finally {
    redeeming.value = false
  }
}

const loadMoreCredits = async () => {
  if (creditLoading.value || creditList.value.length >= creditTotal.value) return
  creditLoading.value = true
  try {
    const next = creditPage.value + 1
    const resp = await getCreditTransactions({ page: next, page_size: 10 })
    creditList.value = creditList.value.concat((resp.list || []) as CreditTransaction[])
    creditTotal.value = Number(resp.total || creditTotal.value)
    creditPage.value = next
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.membership.loadFailed')))
  } finally {
    creditLoading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
/* 分组标题行：标题 + 右侧账户余额（与 iOS 分组标题同一行，可直接看到余额） */
.mm-sectitle {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}
.mm-sectitle__balance {
  font-size: 13px;
  font-weight: 400;
  color: var(--ios-label-2, var(--aicss-muted));
  white-space: nowrap;
}
/* 业务区块留白（.ios-card 已由 ios.css 的页面级 inset 规则统一处理） */
.ios-page > .mm-hero,
.ios-page > .mm-stats,
.ios-page > .mm-buy,
.ios-page > .mm-hint,
.ios-page > .mm-flow,
.ios-page > .mm-more,
.ios-page > .m-note,
.ios-page > .m-state {
  margin-left: 16px;
  margin-right: 16px;
}

/* 会员状态卡：主题强调色渐变，与首页语音按钮同一色系 */
.mm-hero {
  margin-top: 0;
  padding: 18px 16px;
  border-radius: 14px;
  background: linear-gradient(
    135deg,
    var(--aicss-accent),
    color-mix(in srgb, var(--aicss-accent) 55%, var(--color-white))
  );
  color: var(--color-white);
  box-shadow: var(--aicss-shadow-card);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.mm-hero__row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}
.mm-hero__plan {
  font-size: 17px;
  font-weight: 700;
}
.mm-hero__credits {
  font-size: 22px;
  font-weight: 800;
  letter-spacing: 0.02em;
}
.mm-hero__meta {
  font-size: 12px;
  opacity: 0.85;
}

.mm-stats {
  margin-top: 12px;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
}
.mm-stat {
  padding: 12px 8px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  border-right: 1px solid var(--aicss-border);
}
.mm-stat:last-child {
  border-right: 0;
}
.mm-stat__label {
  font-size: 11px;
  color: var(--aicss-subtle);
}
.mm-stat__value {
  font-size: 14px;
  font-weight: 700;
  color: var(--aicss-text);
}

.mm-plan {
  align-items: center;
}
.mm-plan.is-on {
  background: var(--aicss-accent-soft);
}
.mm-plan__main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.mm-plan__name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--aicss-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mm-plan__meta {
  font-size: 11px;
  color: var(--aicss-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mm-plan__check {
  color: var(--aicss-accent);
  font-size: 13px;
  flex: 0 0 auto;
}
.mm-plan__price {
  font-size: 15px;
  font-weight: 700;
  color: var(--aicss-accent-text);
  flex: 0 0 auto;
}

.mm-buy {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 10px;
}
.mm-pay {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.mm-chip {
  appearance: none;
  border: 1px solid var(--aicss-border-strong);
  background: var(--aicss-surface);
  color: var(--aicss-text-2);
  border-radius: 999px;
  padding: 6px 14px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.mm-chip.is-on {
  border-color: var(--aicss-accent);
  color: var(--aicss-accent-text);
  background: var(--aicss-accent-soft);
}
.mm-hint {
  margin: 0;
  font-size: 11.5px;
  color: var(--aicss-danger);
}

.mm-redeem {
  display: flex;
  gap: 8px;
  padding: 10px;
  align-items: center;
}
.mm-input {
  flex: 1;
  min-width: 0;
  height: 38px;
  border-radius: 10px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
  color: var(--aicss-text);
  padding: 0 12px;
  font: inherit;
  font-size: 13px;
  outline: none;
}
.mm-input:focus {
  border-color: var(--aicss-accent);
}

.mm-empty {
  margin: 0;
  padding: 18px 14px;
  text-align: center;
  font-size: 12px;
  color: var(--aicss-muted);
}
.mm-flow {
  flex: 0 0 auto;
  font-size: 13.5px;
  font-weight: 700;
}
.mm-flow.is-in {
  color: var(--aicss-success);
}
.mm-flow.is-out {
  color: var(--aicss-muted);
}
.mm-more {
  justify-content: center;
}
.mm-more__label {
  flex: 1;
  text-align: center;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--aicss-accent-text);
}

.mm-order__right {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
  flex: 0 0 auto;
}
.mm-order__status {
  font-size: 11px;
  color: var(--aicss-subtle);
}
.mm-foot {
  margin: 14px 2px 0;
  font-size: 11px;
  line-height: 1.6;
  color: var(--aicss-subtle);
}
.mm-foot__link {
  color: var(--aicss-accent-text);
  font-weight: 600;
}
.mm-mini {
  flex: 0 0 auto;
  padding: 4px 10px;
  font-size: 11px;
}
.mm-refund {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
}
.mm-refund__title {
  margin: 0;
  font-size: 13px;
  font-weight: 700;
  color: var(--aicss-text);
}
.mm-balance {
  margin-top: 12px;
  padding-bottom: 4px;
}
.mm-balance__hint {
  margin: 0;
  padding: 4px 12px 10px;
  color: var(--aicss-muted);
  font-size: 11px;
  line-height: 1.5;
}
</style>
