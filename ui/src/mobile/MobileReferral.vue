<template>
  <div class="m-page m-page--inset">
    <MobileTopBar :title="t('mobile.referral.title')" back-to="/m/mine">
      <template #right>
        <button
          type="button"
          class="m-iconbtn"
          :aria-label="t('mobile.common.refresh')"
          :disabled="loading"
          @click="load"
        >
          <icon-refresh />
        </button>
      </template>
    </MobileTopBar>

    <p v-if="loading && !distribution" class="m-state">{{ t('mobile.common.loading') }}</p>

    <template v-else>
      <!-- 佣金概览 -->
      <section class="mr-hero">
        <span class="mr-hero__label">{{ t('mobile.referral.commissionLabel') }}</span>
        <span class="mr-hero__amount">¥{{ commission }}</span>
        <span class="mr-hero__meta">
          {{ t('mobile.referral.withdrawnLabel') }} ¥{{ withdrawn }} ·
          {{ t('mobile.referral.subordinateCount', { n: subordinateCount }) }}
        </span>
      </section>

      <!-- 邀请好友 -->
      <div class="m-sectitle">{{ t('mobile.referral.inviteSection') }}</div>
      <div class="m2-card">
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
        <img v-if="qrcodeUrl" :src="qrcodeUrl" class="mr-qr" :alt="t('mobile.referral.title')" />
      </div>
      <p class="m2-note">{{ t('mobile.referral.inviteHint') }}</p>

      <!-- 提现 -->
      <div class="m-sectitle">{{ t('mobile.referral.withdrawSection') }}</div>
      <div class="m2-card mr-withdraw">
        <input
          v-model="withdrawDraft"
          class="mm-input"
          type="number"
          inputmode="decimal"
          min="1"
          :placeholder="t('mobile.referral.withdrawPlaceholder')"
          @keyup.enter="withdraw"
        />
        <button
          type="button"
          class="m2-btn m2-btn--primary"
          :disabled="!canWithdraw"
          @click="withdraw"
        >
          {{ withdrawing ? t('mobile.referral.withdrawing') : t('mobile.referral.withdrawAction') }}
        </button>
      </div>

      <div v-if="withdrawals.length" class="m2-card mr-list">
        <div v-for="item in withdrawals" :key="item.id" class="m2-row">
          <span class="m2-row__label">{{ formatTime(item.created_at) }}</span>
          <span class="m2-row__value">¥{{ Number(item.amount).toFixed(2) }}</span>
          <span class="mr-tag">{{ withdrawStatus(item.status) }}</span>
        </div>
      </div>

      <!-- 我的下级 -->
      <div class="m-sectitle">{{ t('mobile.referral.subordinatesSection') }}</div>
      <div class="m2-card">
        <p v-if="!subordinates.length" class="mm-empty">{{ t('mobile.referral.subordinatesEmpty') }}</p>
        <div v-for="item in subordinates" :key="item.id" class="m2-row">
          <span class="m2-row__label">{{ item.name || item.email || '-' }}</span>
          <span class="m2-row__value">{{ formatTime(item.bound_at) }}</span>
        </div>
      </div>

      <!-- 佣金记录 -->
      <div class="m-sectitle">{{ t('mobile.referral.commissionSection') }}</div>
      <div class="m2-card">
        <p v-if="!commissions.length" class="mm-empty">{{ t('mobile.referral.commissionEmpty') }}</p>
        <div v-for="item in commissions" :key="item.id" class="m2-row">
          <span class="m2-row__label">{{ item.buyer_name || item.description || '-' }}</span>
          <span class="mr-in">+¥{{ Number(item.amount).toFixed(2) }}</span>
          <span class="m2-row__value">{{ formatTime(item.created_at) }}</span>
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
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'

import { getBalanceProfile, createWithdrawal, listWithdrawals } from '@/shared/services/balance'
import {
  getMyDistribution,
  getDistributionQrcode,
  listMyCommissions,
  listSubordinates,
} from '@/shared/services/distribution'
import type { BalanceProfile, WithdrawalRecord } from '@/shared/models/commerce'
import type {
  DistributionCommission,
  DistributionSubordinate,
  MyDistribution,
} from '@/shared/models/distribution'
import { getErrorMessage } from '@/shared/utils/error'
import MobileTopBar from './components/MobileTopBar.vue'

const { t } = useI18n()

const loading = ref(false)
const withdrawing = ref(false)

const profile = ref<BalanceProfile | null>(null)
const distribution = ref<MyDistribution | null>(null)
const withdrawals = ref<WithdrawalRecord[]>([])
const subordinates = ref<DistributionSubordinate[]>([])
const commissions = ref<DistributionCommission[]>([])
const qrcodeUrl = ref('')
const shareUrl = ref('')

const withdrawDraft = ref('')

const commission = computed(() => Number(profile.value?.commission_balance || 0).toFixed(2))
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
  return withdrawAmount.value <= Number(profile.value?.commission_balance || 0)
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

const load = async () => {
  loading.value = true
  try {
    const [p, dist, w, subs, comm] = await Promise.all([
      getBalanceProfile().catch(() => null),
      getMyDistribution().catch(() => null),
      listWithdrawals({ current_page: 1, page_size: 5 }).catch(() => ({ list: [] })),
      listSubordinates({ current_page: 1, page_size: 20 }).catch(() => ({ list: [] })),
      listMyCommissions({ current_page: 1, page_size: 20 }).catch(() => ({ list: [] })),
    ])
    profile.value = p
    distribution.value = dist
    shareUrl.value = dist?.share_url || ''
    withdrawals.value = (w.list || []) as WithdrawalRecord[]
    subordinates.value = (subs.list || []) as DistributionSubordinate[]
    commissions.value = (comm.list || []) as DistributionCommission[]

    try {
      const qr = await getDistributionQrcode()
      qrcodeUrl.value = qr?.qrcode_url || ''
      if (qr?.share_url) shareUrl.value = qr.share_url
    } catch {
      /* 二维码失败不影响分享链接 */
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.referral.loadFailed')))
  } finally {
    loading.value = false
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

const withdraw = async () => {
  if (withdrawAmount.value < 1) {
    Message.warning(t('mobile.referral.minAmount'))
    return
  }
  if (withdrawAmount.value > Number(profile.value?.commission_balance || 0)) {
    Message.warning(t('mobile.referral.exceedBalance'))
    return
  }
  if (!canWithdraw.value) return
  withdrawing.value = true
  try {
    await createWithdrawal(withdrawAmount.value)
    Message.success(t('mobile.referral.withdrawSuccess'))
    withdrawDraft.value = ''
    await load()
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.referral.withdrawFailed')))
  } finally {
    withdrawing.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.mr-hero {
  margin-top: 10px;
  padding: 18px 16px;
  border-radius: var(--aicss-radius);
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

.mm-empty {
  margin: 0;
  padding: 18px 14px;
  text-align: center;
  font-size: 12px;
  color: var(--aicss-muted);
}
</style>
