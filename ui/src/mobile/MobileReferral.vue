<template>
  <div class="ios-page">
    <IosNavBar :title="t('mobile.referral.title')" back-to="/m/mine">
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

    <p v-if="loading && !distribution" class="m-state">{{ t('mobile.common.loading') }}</p>

    <template v-else>
      <!-- 佣金概览 -->
      <section class="mr-hero">
        <span class="mr-hero__label">{{ t('mobile.referral.availableLabel') }}</span>
        <span class="mr-hero__amount">¥{{ commission }}</span>
        <span class="mr-hero__frozen">{{ t('mobile.referral.frozenLabel') }} ¥{{ frozen }}</span>
        <p class="mr-hero__hint">{{ t('mobile.referral.frozenHint') }}</p>
        <span class="mr-hero__meta">
          {{ t('mobile.referral.withdrawnLabel') }} ¥{{ withdrawn }} ·
          {{ t('mobile.referral.subordinateCount', { n: subordinateCount }) }}
        </span>
      </section>

      <!-- 邀请好友 -->
      <div class="m-sectitle">{{ t('mobile.referral.inviteSection') }}</div>
      <div class="ios-card">
        <div class="m2-row">
          <span class="m2-row__label">{{ t('mobile.referral.referralCode') }}</span>
          <span class="m2-row__value">{{ referralCode || '-' }}</span>
          <button
            type="button"
            class="mr-copy"
            :disabled="!referralCode"
            :aria-label="t('mobile.referral.copy')"
            @click="copy(referralCode)"
          >
            <icon-copy />
          </button>
        </div>
        <div class="m2-row">
          <span class="m2-row__label">{{ t('mobile.referral.shareLink') }}</span>
          <span class="m2-row__value mr-link">{{ shareUrl || '-' }}</span>
          <button
            type="button"
            class="mr-copy"
            :disabled="!shareUrl"
            :aria-label="t('mobile.referral.copy')"
            @click="copy(shareUrl)"
          >
            <icon-copy />
          </button>
        </div>
        <div v-if="commissionRate" class="m2-row">
          <span class="m2-row__label">{{ t('mobile.referral.rateLabel') }}</span>
          <span class="m2-row__value">{{ commissionRate }}</span>
        </div>
      </div>

      <!-- 面对面扫码注册：二维码 + 保存到相册（手机场景的主入口） -->
      <div class="m-sectitle">{{ t('mobile.referral.scanTitle') }}</div>
      <div class="ios-card mr-scan">
        <p class="mr-scan__hint">{{ t('mobile.referral.scanSubtitle') }}</p>
        <div class="mr-scan__qr">
          <img
            v-if="qrcodeUrl"
            :src="qrcodeUrl"
            class="mr-qr"
            :alt="t('mobile.referral.scanTitle')"
            data-test="referral-qrcode"
          />
          <span v-else-if="qrLoading" class="mr-scan__state">
            {{ t('mobile.referral.qrLoading') }}
          </span>
          <span v-else class="mr-scan__state">
            {{ t('mobile.referral.qrUnavailable') }}
          </span>
        </div>
        <button
          type="button"
          class="m2-primary"
          :disabled="!qrcodeUrl || savingQr"
          data-test="referral-save-qr"
          @click="saveQrcode"
        >
          {{ t('mobile.referral.saveQr') }}
        </button>
      </div>
      <p class="m2-note">{{ t('mobile.referral.inviteHint') }}</p>

      <!-- 提现 -->
      <div class="m-sectitle">{{ t('mobile.referral.withdrawSection') }}</div>
      <div class="ios-card mr-withdraw">
        <input
          v-model="withdrawDraft"
          class="mm-input"
          type="number"
          inputmode="decimal"
          min="1"
          :placeholder="t('mobile.referral.withdrawPlaceholder')"
        />
        <input
          v-model="payoutName"
          class="mm-input"
          :placeholder="t('mobile.referral.payoutNamePlaceholder')"
          maxlength="32"
        />
        <input
          v-model="payoutPhone"
          class="mm-input"
          type="tel"
          inputmode="numeric"
          :placeholder="t('mobile.referral.payoutPhonePlaceholder')"
          maxlength="20"
        />
        <input
          v-model="payoutBank"
          class="mm-input"
          :placeholder="t('mobile.referral.payoutBankPlaceholder')"
          maxlength="64"
        />
        <input
          v-model="payoutCard"
          class="mm-input"
          inputmode="numeric"
          :placeholder="t('mobile.referral.payoutCardPlaceholder')"
          maxlength="24"
        />
        <button
          type="button"
          class="ios-btn ios-btn--filled ios-btn--block"
          :disabled="!canWithdraw"
          @click="withdraw"
        >
          {{ withdrawing ? t('mobile.referral.withdrawing') : t('mobile.referral.withdrawAction') }}
        </button>
      </div>

      <div v-if="withdrawals.length" class="ios-card mr-list">
        <div v-for="item in withdrawals" :key="item.id" class="m2-row">
          <span class="m2-row__label">
            {{ formatTime(item.created_at) }}
            <span v-if="item.bank_card_masked" class="mr-payout-meta">{{ item.bank_card_masked }}</span>
          </span>
          <span class="m2-row__value">¥{{ Number(item.amount).toFixed(2) }}</span>
          <span class="mr-tag">{{ withdrawStatus(item.status) }}</span>
        </div>
      </div>

      <!-- 我的下级 -->
      <div class="m-sectitle">{{ t('mobile.referral.subordinatesSection') }}</div>
      <div class="ios-card">
        <p v-if="!subordinates.length" class="mm-empty">{{ t('mobile.referral.subordinatesEmpty') }}</p>
        <div v-for="item in subordinates" :key="item.id" class="m2-row">
          <span class="m2-row__label">{{ item.name || item.email || '-' }}</span>
          <span class="m2-row__value">{{ formatTime(item.bound_at) }}</span>
        </div>
      </div>

      <!-- 佣金记录 -->
      <div class="m-sectitle">{{ t('mobile.referral.commissionSection') }}</div>
      <div class="ios-card">
        <p v-if="!commissions.length" class="mm-empty">{{ t('mobile.referral.commissionEmpty') }}</p>
        <div v-for="item in commissions" :key="item.id" class="m2-row">
          <span class="m2-row__label">
            {{ item.buyer_name || item.description || t('mobile.referral.refundCommissionFallback') }}
            <span v-if="item.entry_type === 'commission_refund'" class="mr-payout-meta">
              {{ t('mobile.referral.commissionRefundSuffix') }}<template v-if="item.order_no"> · {{ item.order_no }}</template>
            </span>
            <span v-else-if="item.frozen && item.frozen_until" class="mr-payout-meta">
              {{ t('mobile.referral.commissionFrozenUntil', { time: formatTime(item.frozen_until) }) }}
            </span>
          </span>
          <span class="mr-in" :class="{ 'is-refund': item.entry_type === 'commission_refund' || Number(item.amount) < 0 }">
            {{ Number(item.amount) < 0 ? '-' : '+' }}¥{{ Math.abs(Number(item.amount || 0)).toFixed(2) }}
          </span>
          <span class="mr-tag">{{ commissionStateLabel(item) }}</span>
          <span class="m2-row__value">{{ formatTime(item.created_at) }}</span>
        </div>
      </div>

      <!-- 退款记录：我的订单退款 + 下级退款导致的佣金回退 -->
      <div class="m-sectitle">{{ t('mobile.referral.refundSection') }}</div>
      <div class="ios-card">
        <p v-if="!refundFeed.length" class="mm-empty">{{ t('mobile.referral.refundEmpty') }}</p>
        <div v-for="item in refundFeed" :key="item.key" class="m2-row">
          <span class="m2-row__label">
            {{ item.tag }} · {{ item.title }}
            <span class="mr-payout-meta">{{ item.sub }}{{ item.sub ? ' · ' : '' }}{{ item.status }}</span>
          </span>
          <span class="mr-in" :class="{ 'is-refund': !item.positive }">{{ item.amount }}</span>
          <span class="m2-row__value">{{ formatTime(item.time) }}</span>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
/**
 * 移动端「分享赚钱」（`/m/referral`）。
 *
 * 从会员中心拆出的独立板块：分销（邀请码/链接/二维码）、提现（申请 + 记录）、
 * 下级与佣金记录。会员中心只保留充值/兑换/订单/算力流水，避免单页堆满两套业务。
 */
import { computed, onMounted, ref } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'

import { getBalanceProfile, createWithdrawal, listWithdrawals } from '@/shared/services/balance'
import { listRefunds } from '@/shared/services/commerce'
import {
  getMyDistribution,
  getDistributionQrcode,
  listMyCommissions,
  listSubordinates,
} from '@/shared/services/distribution'
import type { BalanceProfile, RefundRecord, WithdrawalRecord } from '@/shared/models/commerce'
import type {
  DistributionCommission,
  DistributionSubordinate,
  MyDistribution,
} from '@/shared/models/distribution'
import { getErrorMessage } from '@/shared/utils/error'
import { saveFileNative } from '@/shared/utils/native-bridge'
import { IosNavBar } from './components/ios'

const { t } = useI18n()

const loading = ref(false)
const withdrawing = ref(false)

const profile = ref<BalanceProfile | null>(null)
const distribution = ref<MyDistribution | null>(null)
const withdrawals = ref<WithdrawalRecord[]>([])
const refundRecords = ref<RefundRecord[]>([])
const subordinates = ref<DistributionSubordinate[]>([])
const commissions = ref<DistributionCommission[]>([])
const qrcodeUrl = ref('')
const shareUrl = ref('')
const qrLoading = ref(false)
const savingQr = ref(false)

const withdrawDraft = ref('')
const payoutName = ref('')
const payoutPhone = ref('')
const payoutBank = ref('')
const payoutCard = ref('')

// 可提现余额 = 当前余额 balance（佣金与充值都入 balance，提现也扣 balance）。
// 不能用 commission_balance（= 累计佣金 total_commission，只增不减，买套餐后不会减少）。
const commission = computed(() => Number(profile.value?.balance || 0).toFixed(2))
const frozen = computed(() => Number(profile.value?.frozen_balance || 0).toFixed(2))
const withdrawn = computed(() => Number(profile.value?.total_withdrawn || 0).toFixed(2))
const referralCode = computed(() => distribution.value?.referral_code || '')
const subordinateCount = computed(() => Number(distribution.value?.subordinate_count || 0))
const commissionRate = computed(() => {
  const raw = Number(distribution.value?.commission_rate || 0)
  if (!raw) return ''
  // 接口可能返回小数比例（0.3）或百分数（30），两种都要显示成 30%
  const percent = raw <= 1 ? raw * 100 : raw
  return `${Math.round(percent * 10) / 10}%`
})

const withdrawAmount = computed(() => Number(withdrawDraft.value || 0))
const canWithdraw = computed(() => {
  if (withdrawing.value) return false
  if (withdrawAmount.value < 1) return false
  return withdrawAmount.value <= Number(profile.value?.balance || 0)
})

const formatTime = (value: number | null) => {
  if (!value) return '-'
  const date = new Date(value * 1000)
  return `${date.getMonth() + 1}-${String(date.getDate()).padStart(2, '0')} ${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`
}

const withdrawStatus = (status: string) => {
  const key = `mobile.referral.status.${status}`
  const label = t(key)
  return label === key ? status : label
}

const commissionStateLabel = (item: DistributionCommission) => {
  if (item.entry_type === 'commission_refund' || item.clawed_back) return t('mobile.referral.commissionClawedBack')
  if (item.frozen) return t('mobile.referral.commissionFrozen')
  return t('mobile.referral.commissionAvailable')
}

// 统一退款记录：我的订单退款（+金额）与下级退款导致的佣金回退（-金额）
const refundFeed = computed(() => {
  const own = refundRecords.value.map((r) => ({
    key: `own-${r.id}`,
    tag: t('mobile.referral.refundOwnTag'),
    title: r.order_no,
    sub: '',
    amount: `+¥${Number(r.refund_amount ?? r.amount ?? 0).toFixed(2)}`,
    positive: true,
    status: withdrawStatus(r.status),
    time: r.created_at,
  }))
  const commissionRefunds = commissions.value
    .filter((c) => c.entry_type === 'commission_refund')
    .map((c) => ({
      key: `comm-${c.id}`,
      tag: t('mobile.referral.refundCommissionTag'),
      title: c.buyer_name || t('mobile.referral.refundCommissionFallback'),
      sub: c.order_no || '',
      amount: `-¥${Math.abs(Number(c.amount || 0)).toFixed(2)}`,
      positive: false,
      status: t('mobile.referral.commissionClawedBack'),
      time: c.created_at,
    }))
  return [...own, ...commissionRefunds].sort((a, b) => (b.time || 0) - (a.time || 0))
})

const load = async () => {
  loading.value = true
  try {
    const [p, dist, w, subs, comm, refunds] = await Promise.all([
      getBalanceProfile().catch(() => null),
      getMyDistribution().catch(() => null),
      listWithdrawals({ current_page: 1, page_size: 5 }).catch(() => ({ list: [] })),
      listSubordinates({ current_page: 1, page_size: 20 }).catch(() => ({ list: [] })),
      listMyCommissions({ current_page: 1, page_size: 20 }).catch(() => ({ list: [] })),
      listRefunds({ current_page: 1, page_size: 10 }).catch(() => ({ list: [] })),
    ])
    profile.value = p
    distribution.value = dist
    shareUrl.value = dist?.share_url || ''
    withdrawals.value = (w.list || []) as WithdrawalRecord[]
    refundRecords.value = ((refunds as { list?: RefundRecord[] }).list || []) as RefundRecord[]
    subordinates.value = (subs.list || []) as DistributionSubordinate[]
    commissions.value = (comm.list || []) as DistributionCommission[]

    qrLoading.value = true
    try {
      // 分享链接优先取分销概要；缺失时向后端要（/distribution/qrcode 的 JSON 降级）
      let url = shareUrl.value
      if (!url) {
        const qr = await getDistributionQrcode()
        url = qr?.share_url || ''
        if (url) shareUrl.value = url
      }
      if (url) {
        // qrcode 是 CJS 包：用动态 import 取 CJS 互操作后的默认导出，
        // 静态 `import QRCode from 'qrcode'` 在生产构建里会变成 undefined
        // （ReferenceError: QRCode is not defined，2026-12-13 实测）。
        const mod = (await import('qrcode')) as unknown as {
          default?: { toDataURL: (text: string, opts?: object) => Promise<string> }
          toDataURL?: (text: string, opts?: object) => Promise<string>
        }
        const QRCode = mod.default ?? mod
        qrcodeUrl.value = await QRCode.toDataURL(url, { margin: 1, width: 480 })
      } else {
        qrcodeUrl.value = ''
      }
    } catch (err) {
      // 二维码失败不影响分享链接；打印原因（前端库异常时不能静默）
      console.error('[referral] qrcode generate failed', err)
    } finally {
      qrLoading.value = false
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.referral.loadFailed')))
  } finally {
    loading.value = false
  }
}

/**
 * 保存二维码到相册（手机场景的主要动作：面对面让对方扫）。
 *
 * 走 fetch→blob→objectURL→a[download]；iOS Safari 对 download 支持有限，
 * 失败时提示用户长按二维码保存（比报错更有用）。
 */
const saveQrcode = async () => {
  if (!qrcodeUrl.value || savingQr.value) return
  savingQr.value = true
  try {
    const response = await fetch(qrcodeUrl.value)
    const blob = await response.blob()
    // App 内写设备文档目录（WebView 的 a[download] 在 Android/iOS 上不可靠）
    if (await saveFileNative(blob, `invite-${referralCode.value || 'qr'}.png`)) {
      Message.success(t('mobile.referral.saveQrSuccess'))
      return
    }
    const objectUrl = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = objectUrl
    link.download = `invite-${referralCode.value || 'qr'}.png`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(objectUrl)
    Message.success(t('mobile.referral.saveQrSuccess'))
  } catch {
    Message.error(t('mobile.referral.saveQrFailed'))
  } finally {
    savingQr.value = false
  }
}

const copy = async (value: string) => {
  if (!value) return
  try {
    await navigator.clipboard.writeText(value)
    Message.success(t('mobile.referral.copied'))
  } catch {
    Message.error(t('mobile.referral.copyFailed'))
  }
}

const luhnValid = (card: string): boolean => {
  const digits = card.split('').map(Number)
  let sum = 0
  const parity = digits.length % 2
  for (let i = 0; i < digits.length; i += 1) {
    if (i % 2 === parity) {
      const doubled = digits[i] * 2
      sum += doubled > 9 ? doubled - 9 : doubled
    } else {
      sum += digits[i]
    }
  }
  return sum % 10 === 0
}

const normalizePayout = () => {
  const name = payoutName.value.trim()
  if (name.length < 2 || name.length > 32) {
    Message.warning(t('mobile.referral.payoutInvalidName'))
    return null
  }
  let phone = payoutPhone.value.replace(/[\s-]/g, '')
  if (phone.startsWith('+86')) phone = phone.slice(3)
  if (!/^1[3-9]\d{9}$/.test(phone)) {
    Message.warning(t('mobile.referral.payoutInvalidPhone'))
    return null
  }
  const bank = payoutBank.value.trim()
  if (bank.length < 2 || bank.length > 64) {
    Message.warning(t('mobile.referral.payoutInvalidBank'))
    return null
  }
  const card = payoutCard.value.replace(/[\s-]/g, '')
  if (!/^\d{16,19}$/.test(card) || !luhnValid(card)) {
    Message.warning(t('mobile.referral.payoutInvalidCard'))
    return null
  }
  return { account_name: name, bank_card_no: card, bank_name: bank, phone }
}

const doWithdraw = async () => {
  const payout = normalizePayout()
  if (!payout) return
  if (!canWithdraw.value) return
  withdrawing.value = true
  try {
    await createWithdrawal(withdrawAmount.value, payout)
    Message.success(t('mobile.referral.withdrawSuccess'))
    withdrawDraft.value = ''
    payoutName.value = ''
    payoutPhone.value = ''
    payoutBank.value = ''
    payoutCard.value = ''
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.referral.withdrawFailed')))
  } finally {
    withdrawing.value = false
  }
}

const withdraw = async () => {
  if (withdrawAmount.value < 1) {
    Message.warning(t('mobile.referral.minAmount'))
    return
  }
  if (withdrawAmount.value > Number(profile.value?.balance || 0)) {
    Message.warning(t('mobile.referral.exceedBalance'))
    return
  }
  const payout = normalizePayout()
  if (!payout) return
  Modal.confirm({
    title: t('mobile.referral.withdrawConfirmTitle'),
    content: t('mobile.referral.withdrawConfirmContent', {
      amount: withdrawAmount.value.toFixed(2),
      name: payout.account_name,
      bank: payout.bank_name,
      card: `****${payout.bank_card_no.slice(-4)}`,
    }),
    okText: t('mobile.referral.withdrawAction'),
    cancelText: t('mobile.common.cancel'),
    onOk: () => void doWithdraw(),
  })
}

onMounted(load)
</script>

<style scoped>
.mr-scan {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.mr-scan__hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--aicss-muted);
  text-align: center;
}

.mr-scan__qr {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 168px;
}

.mr-scan__state {
  font-size: 12px;
  color: var(--aicss-muted);
}

.mr-qr {
  width: 168px;
  height: 168px;
  border-radius: 10px;
  background: var(--color-white);
}

.m2-primary {
  width: 100%;
  padding: 10px 0;
  border: none;
  border-radius: 10px;
  background: var(--aicss-accent);
  color: var(--color-white);
  font-size: 14px;
  font-weight: 500;
}

.m2-primary:disabled {
  opacity: 0.5;
}

.mr-hero {
  margin: 0 16px;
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
.mr-hero__label {
  font-size: 12px;
  opacity: 0.85;
}
.mr-hero__amount {
  font-size: 26px;
  font-weight: 800;
  letter-spacing: 0.02em;
}
.mr-hero__meta {
  font-size: 12px;
  opacity: 0.85;
}
.mr-hero__frozen {
  font-size: 12.5px;
  font-weight: 600;
  opacity: 0.95;
}
.mr-hero__hint {
  margin: 0;
  font-size: 11px;
  line-height: 1.5;
  opacity: 0.82;
}

.mr-copy {
  appearance: none;
  width: 30px;
  height: 30px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border-strong);
  background: var(--aicss-surface);
  color: var(--aicss-text-2);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex: 0 0 auto;
}
.mr-copy:disabled {
  opacity: 0.4;
  cursor: default;
}
.mr-link {
  max-width: 46%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mr-qr {
  display: block;
  width: 150px;
  height: 150px;
  margin: 8px auto 14px;
  border-radius: 10px;
  object-fit: contain;
  background: var(--color-white);
}

.mr-withdraw {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  align-items: stretch;
}
.mr-payout-meta {
  display: block;
  font-size: 10.5px;
  color: var(--aicss-subtle);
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

.mr-list {
  margin-top: 10px;
}
.mr-tag {
  flex: 0 0 auto;
  font-size: 10.5px;
  padding: 2px 8px;
  border-radius: 999px;
  color: var(--aicss-accent-text);
  background: var(--aicss-accent-soft);
}
.mr-in {
  flex: 0 0 auto;
  font-size: 13px;
  font-weight: 700;
  color: var(--aicss-success);
}
.mr-in.is-refund {
  color: var(--aicss-danger);
}

.mm-empty {
  margin: 0;
  padding: 18px 14px;
  text-align: center;
  font-size: 12px;
  color: var(--aicss-muted);
}
</style>
