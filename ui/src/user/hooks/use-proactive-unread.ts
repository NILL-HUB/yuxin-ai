import { ref } from 'vue'
import { getProactiveFeedUnreadCount } from '@/shared/services/proactive-feed'

// 模块级单例：侧栏角标与审批页共享同一份未读数，
// 避免两个组件各自维护计数后互相打架。
const unreadCount = ref(0)

/**
 * 小钰动态未读数（侧栏角标的数据源）。
 *
 * 角标是旁路展示：拉取失败保持旧值，不打扰用户；
 * 增减由调用方在「已读 / 全部已读 / 收到实时提醒」时显式驱动。
 */
export const useProactiveUnread = () => {
  const refresh = async () => {
    try {
      const resp = await getProactiveFeedUnreadCount()
      unreadCount.value = Math.max(0, Number(resp.data?.count || 0))
    } catch {
      // 保持旧值：角标不准比弹错误提示更不打扰
    }
  }

  const increment = (count = 1) => {
    unreadCount.value = Math.max(0, unreadCount.value + count)
  }

  const decrement = (count = 1) => {
    unreadCount.value = Math.max(0, unreadCount.value - count)
  }

  const reset = () => {
    unreadCount.value = 0
  }

  return { unreadCount, refresh, increment, decrement, reset }
}
