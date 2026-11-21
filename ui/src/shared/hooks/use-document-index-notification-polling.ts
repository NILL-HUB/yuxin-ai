import { ref, onUnmounted } from 'vue'
import { getNotifications } from '@/shared/services/notification'
import { createAdaptivePolling } from '@/shared/hooks/use-adaptive-polling'
import type { DocumentIndexNotification } from '@/shared/models/notification'

const isDocumentIndexNotification = (notification: unknown): notification is DocumentIndexNotification => {
  return (
    typeof notification === 'object' &&
    notification !== null &&
    'dataset_id' in notification &&
    'document_id' in notification
  )
}

/**
 * 文档索引完成通知的轮询兜底（WebSocket 未就绪时才由 App.vue 启动）。
 *
 * 统一走自适应轮询：有新通知立即回调并保持 5s 节奏；连续无变化退到 30s；
 * 页面隐藏自动暂停。注意这是**兜底通道**，主通道是 document_index WebSocket。
 */
export const useDocumentIndexNotificationPolling = () => {
  const notifications = ref<DocumentIndexNotification[]>([])
  const isLoading = ref(false)
  let handler: ((notifications: DocumentIndexNotification[]) => void) | null = null

  /**
   * 拉取通知
   */
  const fetchNotifications = async (): Promise<DocumentIndexNotification[]> => {
    if (isLoading.value) {
      return []
    }

    try {
      isLoading.value = true
      const response = await getNotifications(1, 10, 'document')
      const notificationList = Array.isArray(response.list) ? response.list : []

      return notificationList.filter(
        (notification): notification is DocumentIndexNotification =>
          isDocumentIndexNotification(notification) &&
          Boolean(notification.dataset_id && notification.document_id) && !notification.is_read,
      )
    } catch (error) {
      console.error('Failed to fetch notifications:', error)
    } finally {
      isLoading.value = false
    }

    return []
  }

  const poller = createAdaptivePolling({
    run: async () => {
      const newNotifications = await fetchNotifications()
      if (newNotifications.length > 0) {
        handler?.(newNotifications)
        return true
      }
      return false
    },
    activeMs: 5000,
    idleMs: 30_000,
    idleAfter: 3,
  })

  /**
   * 启动轮询
   */
  const startPolling = (callback: (notifications: DocumentIndexNotification[]) => void) => {
    handler = callback
    poller.start() // immediate=true：首次立即拉取
  }

  /**
   * 停止轮询
   */
  const stopPolling = () => {
    poller.stop()
  }

  onUnmounted(() => {
    stopPolling()
    handler = null
  })

  return {
    notifications,
    isLoading,
    fetchNotifications,
    startPolling,
    stopPolling,
  }
}
