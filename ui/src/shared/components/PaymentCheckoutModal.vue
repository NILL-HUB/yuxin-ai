/**
 * 支付收银台（web / App / 移动端共用）。
 *
 * ## 为什么单独抽组件（2026-12-04）
 *
 * 此前 `createOrder` 返回的 `payment_params` **在前端全仓没有任何使用点**：
 * Web 与移动端都只弹一句「订单已创建，请支付完成后刷新查看」，用户根本
 * 无法完成支付。支付链路断在「拿到参数之后」这一步。
 *
 * 本组件是这条链路的**唯一收口**，三端共用。
 *
 * ## 一个订单，两种付法（不要按 pay_type 二选一）
 *
 * `pay_type` 只说明渠道返回的是「跳转 URL」还是「二维码内容」，
 * **不是**「只能这么付」：
 *
 * | pay_type | 原生用法 | 手机上的等价用法 |
 * |---|---|---|
 * | `native` | PC 扫码 | 保存二维码到相册 → 微信/支付宝「扫一扫 → 相册」；或长按识别 |
 * | `page` / `h5` | 点按钮跳转 | 把 `pay_url` 渲染成二维码，同样可扫/可长按/可保存 |
 *
 * 所以两种形态都**同时给二维码与跳转按钮**：PC 用户扫码最顺，
 * 手机用户既可以点按钮唤起 App，也可以保存/长按二维码。不能因为
 * 「手机不能扫自己屏幕」就砍掉二维码——保存到相册和长按识别都是可行路径。
 *
 * ## 其他关键设计
 *
 * - **支付后轮询 `/orders/{order_no}/sync`**：支付回调可能丢失（部署变更/商户配置错），
 *   以渠道查单为准补确认，用户已付钱就不该停在 pending。
 * - **App 用系统浏览器打开**（`Browser.open`）：支付页在 WebView 里常被渠道拒绝，
 *   且系统浏览器能唤起微信/支付宝 App。
 */

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import AppButton from '@/shared/components/AppButton.vue'
import AppModal from '@/shared/components/AppModal.vue'
import { getDistributionQrcodeDataUrl } from '@/shared/utils/qrcode'
import { syncOrderStatus } from '@/shared/services/commerce'
import type { PaymentParams } from '@/shared/models/commerce'

const props = withDefaults(
  defineProps<{
    visible: boolean
    payment: PaymentParams | null
    /** 支付成功（已完成同步确认）时回调，参数为订单号 */
    orderNo?: string
  }>(),
  { orderNo: '' },
)

const emit = defineEmits<{
  (e: 'update:visible', value: boolean): void
  (e: 'paid', orderNo: string): void
  (e: 'cancelled'): void
}>()

const { t } = useI18n()

/** 二维码 data URL；生成失败为空串 → 不显示裂图 */
const qrcodeDataUrl = ref('')
/** 轮询中（用户点了「我已完成支付」或从支付页返回） */
const polling = ref(false)
const paid = ref(false)
const pollError = ref('')
let pollTimer: number | null = null

const payType = computed(() => String(props.payment?.pay_type || ''))
const payUrl = computed(() => String(props.payment?.pay_url || '').trim())
const codeUrl = computed(() => String(props.payment?.code_url || '').trim())

/**
 * 二维码内容：优先 `code_url`（native 预支付串），否则用 `pay_url`。
 *
 * `pay_url` 渲染成二维码同样可扫——手机上保存到相册再用微信/支付宝
 * 「扫一扫 → 从相册选取」即可，PC 上直接扫。这样**任何形态都有二维码入口**，
 * 不再出现「这个渠道在手机上没法付」的死角。
 */
const qrcodeContent = computed(() => codeUrl.value || payUrl.value)
const hasQrcode = computed(() => Boolean(qrcodeContent.value))
const hasRedirect = computed(() => Boolean(payUrl.value))

/** 是否为移动端（决定文案侧重：保存/长按 vs 直接扫） */
const isMobile = computed(() => {
  if (typeof navigator === 'undefined') return false
  const cap = (window as unknown as { Capacitor?: { isNativePlatform?: () => boolean } }).Capacitor
  return Boolean(cap?.isNativePlatform?.()) || /android|iphone|ipad|ipod|mobile/i.test(navigator.userAgent || '')
})

const channelLabel = computed(() =>
  String(props.payment?.provider || '') === 'wechat'
    ? t('membership.status.payment.wechat')
    : t('membership.status.payment.alipay'),
)

/** 生成二维码 */
const buildQrcode = async () => {
  qrcodeDataUrl.value = ''
  const raw = qrcodeContent.value
  if (!raw) return
  qrcodeDataUrl.value = await getDistributionQrcodeDataUrl(raw, 200)
}

watch(
  () => [props.visible, qrcodeContent.value],
  () => {
    if (!props.visible) return
    paid.value = false
    pollError.value = ''
    void buildQrcode()
  },
  { immediate: true },
)

const stopPolling = () => {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
  polling.value = false
}

/**
 * 支付成功后的自动收尾：先让用户看到「已确认」再自动关窗。
 *
 * 此前 paid 后弹窗停在原地，用户已经付完钱却还要再点一次「关闭」——
 * 成功反馈应由父页面的 toast 承担，弹窗没有继续存在的理由。
 */
let autoCloseTimer: number | null = null
const scheduleAutoClose = () => {
  if (autoCloseTimer !== null) window.clearTimeout(autoCloseTimer)
  autoCloseTimer = window.setTimeout(() => {
    autoCloseTimer = null
    emit('update:visible', false)
  }, 800)
}

onUnmounted(() => {
  stopPolling()
  if (autoCloseTimer !== null) window.clearTimeout(autoCloseTimer)
})

/**
 * 轮询订单状态直到 paid（或用户关闭弹窗）。
 *
 * 间隔 2s、上限 60 次（≈2 分钟）：足够覆盖扫码/唤起 App 的常见耗时，
 * 又不至于让用户觉得卡死。超时后提示「可稍后在订单里查看」而不是报错。
 */
const startPolling = (orderNo: string) => {
  if (!orderNo) return
  stopPolling()
  polling.value = true
  pollError.value = ''
  let attempts = 0
  const tick = async () => {
    attempts += 1
    try {
      const order = await syncOrderStatus(orderNo)
      if (String(order?.status || '') === 'paid') {
        paid.value = true
        stopPolling()
        emit('paid', orderNo)
        scheduleAutoClose()
        return
      }
    } catch {
      // 单次失败不打断轮询（网络抖动/渠道暂时不可用）；连续失败才提示
      if (attempts >= 5) {
        pollError.value = t('membership.status.payment.pollFailed')
      }
    }
    if (attempts >= 60) {
      stopPolling()
      pollError.value = t('membership.status.payment.pollTimeout')
    }
  }
  void tick()
  pollTimer = window.setInterval(() => void tick(), 2000)
}

/** 打开支付页：App 用系统浏览器，Web 新标签页 */
const openPaymentUrl = async () => {
  const url = payUrl.value
  if (!url) return
  try {
    const { Browser } = await import('@capacitor/browser')
    await Browser.open({ url })
  } catch {
    window.open(url, '_blank', 'noopener')
  }
  // 打开后即开始轮询：用户支付完成回到本页时状态可能已变更
  if (props.orderNo) startPolling(props.orderNo)
}

const confirmPaid = () => {
  if (props.orderNo) startPolling(props.orderNo)
}

/**
 * 保存二维码到相册。
 *
 * 手机上的关键路径：不跳转、不唤起 App 也能付——微信/支付宝扫一扫都支持
 * 「从相册选取」。用 `<a download>` 触发浏览器保存，比 Clipboard/Canvas
 * 更通用（iOS Safari 会走「存储图像」）。
 */
const savingQrcode = ref(false)
const saveQrcode = () => {
  if (!qrcodeDataUrl.value) return
  savingQrcode.value = true
  try {
    const link = document.createElement('a')
    link.href = qrcodeDataUrl.value
    link.download = `pay-${props.orderNo || 'qrcode'}.png`
    document.body.appendChild(link)
    link.click()
    link.remove()
  } finally {
    window.setTimeout(() => {
      savingQrcode.value = false
    }, 600)
  }
}

const close = () => {
  stopPolling()
  emit('update:visible', false)
  if (!paid.value) emit('cancelled')
}
</script>

<template>
  <AppModal
    :visible="visible"
    :title="t('membership.status.payment.title')"
    :hide-footer="true"
    width="420px"
    @update:visible="(v: boolean) => (!v ? close() : emit('update:visible', v))"
  >
    <div class="space-y-4">
      <div class="flex items-center justify-between text-sm">
        <span class="text-muted">{{ t('membership.status.payment.channel') }}</span>
        <span class="font-medium">{{ channelLabel }}</span>
      </div>
      <div class="flex items-center justify-between text-sm">
        <span class="text-muted">{{ t('membership.status.payment.amount') }}</span>
        <span class="font-medium text-brand">¥{{ Number(payment?.amount || 0).toFixed(2) }}</span>
      </div>

      <!-- 二维码：任何形态都能扫/长按/保存（native 用 code_url，page/h5 用 pay_url） -->
      <div v-if="hasQrcode" class="flex flex-col items-center gap-2 pt-2">
        <img
          v-if="qrcodeDataUrl"
          :src="qrcodeDataUrl"
          :alt="t('membership.status.payment.qrcodeAlt')"
          class="h-[200px] w-[200px] rounded-lg border border-border-c bg-white p-2"
        />
        <p class="text-center text-xs text-muted">
          {{ isMobile ? t('membership.status.payment.scanHintMobile') : t('membership.status.payment.scanHint') }}
        </p>
        <AppButton v-if="isMobile" variant="text" size="small" :loading="savingQrcode" @click="saveQrcode">
          {{ t('membership.status.payment.saveQrcode') }}
        </AppButton>
      </div>

      <!-- 跳转：有 pay_url 就给按钮（native 无 URL 时不给，避免打开空白页） -->
      <div v-if="hasRedirect" class="flex flex-col gap-2">
        <AppButton variant="primary" class="w-full" @click="openPaymentUrl">
          {{ t('membership.status.payment.openPayPage') }}
        </AppButton>
        <p class="text-xs text-muted">{{ t('membership.status.payment.openHint') }}</p>
      </div>

      <p v-if="!hasQrcode && !hasRedirect" class="rounded-lg bg-surface-2 p-3 text-xs text-muted">
        {{ t('membership.status.payment.unsupported') }}
      </p>

      <p v-if="polling" class="text-xs text-muted">{{ t('membership.status.payment.polling') }}</p>
      <p v-if="pollError" class="text-xs text-amber-600">{{ pollError }}</p>

      <div class="flex justify-end gap-2 pt-1">
        <AppButton variant="outline" size="small" @click="close">
          {{ t('common.actions.cancel') }}
        </AppButton>
        <AppButton
          v-if="!paid"
          variant="primary"
          size="small"
          :loading="polling"
          @click="confirmPaid"
        >
          {{ t('membership.status.payment.iPaid') }}
        </AppButton>
      </div>
    </div>
  </AppModal>
</template>
