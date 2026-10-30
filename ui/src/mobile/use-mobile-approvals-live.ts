/**
 * 移动端审批/主动动态的实时状态（模块级单例）。
 *
 * 两个消费者共享同一份状态，避免重复建 WebSocket：
 * - `MobileShell`：导航角标（待确认 + 未读动态）；
 * - `MobileApprovals`：页面列表与已读操作。
 *
 * 数据口径：
 * - 待确认数 = `GET /tool-confirmations?status=pending&page_size=1` 的 total；
 * - 未读动态 = `GET /proactive-feed/unread-count`（与桌面侧栏同一接口）。
 */
import { computed, ref } from 'vue'
import { getToolConfirmations } from '@/shared/services/tool-confirmation'
import { useProactiveFeedWebSocket } from '@/shared/hooks/use-proactive-feed-websocket'
import { useProactiveUnread } from '@/shared/hooks/use-proactive-unread'

/** 实时提醒到达时广播给审批页（页面据此重载列表）。 */
export const MOBILE_APPROVALS_REFRESH_EVENT = 'mobile-approvals:refresh'

const pendingTotal = ref(0)
const proactive = useProactiveUnread()

let socketApi: ReturnType<typeof useProactiveFeedWebSocket> | null = null
let pollTimer: ReturnType<typeof setInterval> | null = null
let started = false

const refreshPendingCount = async () => {
  try {
    const result = await getToolConfirmations({ status: 'pending', page_size: 1 })
    pendingTotal.value = Math.max(0, Number(result.total || 0))
  } catch {
    // 角标是旁路展示：失败保持旧值，不打扰用户
  }
}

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
    window.dispatchEvent(new CustomEvent(MOBILE_APPROVALS_REFRESH_EVENT))
  })

  void refreshAll()
  // 低频兜底：WebSocket 断开/后台恢复时仍能让角标收敛
  pollTimer = setInterval(() => void refreshPendingCount(), 30_000)
  document.addEventListener('visibilitychange', onVisibilityChange)
}

const stop = () => {
  if (!started) return
  started = false
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  document.removeEventListener('visibilitychange', onVisibilityChange)
  socketApi?.disconnect()
  socketApi = null
}

const badgeCount = computed(() => pendingTotal.value + proactive.unreadCount.value)

export const useMobileApprovalsLive = () => ({
  pendingTotal,
  proactiveUnread: proactive.unreadCount,
  badgeCount,
  start,
  stop,
  refreshAll,
  refreshProactiveUnread: proactive.refresh,
  decrementProactiveUnread: proactive.decrement,
})
