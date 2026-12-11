/**
 * 审批中心的实时状态（模块级单例）。
 *
 * 消费者共享同一份状态，避免重复轮询、重复建订阅：
 * - 桌面侧栏「审批中心」角标（`user/layouts/components/LayoutSidebar.vue`）；
 * - 移动端首页角标与审批页列表（`mobile/MobileHome.vue`、`mobile/MobileApprovals.vue`）。
 *
 * 数据口径：
 * - 待确认数 = `GET /tool-confirmations?status=pending&page_size=1` 的 total；
 * - 未读动态 = `GET /proactive-feed/unread-count`（与侧栏同一接口）；
 * - 审批中心角标 = 待确认 + 未读动态（审批页两个页签都等用户处理）。
 *
 * 实时性：
 * - 新待办 / 决议由服务端 `realtime_signal` 的 `approvals` 信号唤醒（后端在
 *   `notify_confirmation_required` / `notify_confirmation_resolved` 发布）；
 * - 小钰动态未读沿用 `proactive_feed_notification` 通知；
 * - 轮询仅作兜底（30s 起、无变化退到 90s、页面隐藏暂停）。
 */
import { computed, ref } from 'vue'

import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'
import { useProactiveFeedWebSocket } from '@/shared/hooks/use-proactive-feed-websocket'
import { useProactiveUnread } from '@/shared/hooks/use-proactive-unread'
import { getToolConfirmations } from '@/shared/services/tool-confirmation'
import { subscribeRealtimeSignal } from '@/shared/services/realtime-signal'

/** 待处理态变化后广播给审批页（页面据此重载列表）。 */
export const APPROVALS_REFRESH_EVENT = 'approvals:refresh'

/** 服务端 `realtime_signal_service.SIGNAL_APPROVALS` 的同名信号。 */
const APPROVALS_SIGNAL = 'approvals'

const pendingTotal = ref(0)
const proactive = useProactiveUnread()

const attentionTotal = computed(() => pendingTotal.value + proactive.unreadCount.value)

let socketApi: ReturnType<typeof useProactiveFeedWebSocket> | null = null
let offApprovalsSignal: (() => void) | null = null
let started = false

const refreshPendingCount = async (): Promise<boolean> => {
  try {
    const result = await getToolConfirmations({ status: 'pending', page_size: 1 })
    const next = Math.max(0, Number(result.total || 0))
    const changed = next !== pendingTotal.value
    pendingTotal.value = next
    return changed
  } catch {
    // 角标是旁路展示：失败保持旧值，不打扰用户
    return false
  }
}

// 低频兜底：推送/订阅断开或后台恢复时仍能让角标收敛；无变化退到 90s，隐藏暂停。
const pendingPoller = createAdaptivePolling({
  run: () => refreshPendingCount(),
  activeMs: 30_000,
  idleMs: 90_000,
  idleAfter: 2,
})

const refreshAll = async () => {
  await Promise.all([refreshPendingCount(), proactive.refresh()])
}

const onVisibilityChange = () => {
  if (document.visibilityState === 'visible') {
    void refreshAll()
  }
}

const start = () => {
  if (started || typeof window === 'undefined') return
  started = true

  socketApi = useProactiveFeedWebSocket()
  socketApi.subscribeToNotifications(() => {
    proactive.increment()
    void refreshPendingCount()
    window.dispatchEvent(new CustomEvent(APPROVALS_REFRESH_EVENT))
  })
  // 审批待办增删（创建 / 确认 / 取消 / 超时）走统一实时信号，立即刷新角标与列表
  offApprovalsSignal = subscribeRealtimeSignal(({ signal }) => {
    if (signal !== APPROVALS_SIGNAL) return
    pendingPoller.wake()
    window.dispatchEvent(new CustomEvent(APPROVALS_REFRESH_EVENT))
  })

  void refreshAll()
  pendingPoller.start() // 30s 起、无变化退到 90s、隐藏暂停
  document.addEventListener('visibilitychange', onVisibilityChange)
}

const stop = () => {
  if (!started) return
  started = false
  pendingPoller.stop()
  document.removeEventListener('visibilitychange', onVisibilityChange)
  offApprovalsSignal?.()
  offApprovalsSignal = null
  socketApi?.disconnect()
  socketApi = null
}

/** 退出登录：把模块级单例清零，避免下一个账号看到上一个账号的角标。 */
const reset = () => {
  pendingTotal.value = 0
  proactive.reset()
}

export const useApprovalsLive = () => ({
  pendingTotal,
  proactiveUnread: proactive.unreadCount,
  /** 审批中心角标数（待确认 + 未读动态） */
  attentionTotal,
  refreshPendingCount,
  refreshAll,
  start,
  stop,
  reset,
  refreshProactiveUnread: proactive.refresh,
  incrementProactiveUnread: proactive.increment,
  decrementProactiveUnread: proactive.decrement,
})
