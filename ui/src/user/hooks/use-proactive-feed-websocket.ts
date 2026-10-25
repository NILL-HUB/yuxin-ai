import { createNotificationWebSocket } from '@/shared/hooks/use-notification-websocket'

export interface ProactiveFeedNotification {
  id: string
  kind: string
  title: string
  summary: string
  reason: string
  priority: string
  /** 投递等级：2 实时提醒 / 3 强制确认 */
  level: number
  requires_ack: boolean
  created_at: string
}

/**
 * 小钰动态实时提醒（L2 起）。
 *
 * 只负责「在线时更快看到」：未连接或离线也不影响动态流落库，
 * 用户回到审批页依旧能看到同一条记录。
 */
export const useProactiveFeedWebSocket =
  createNotificationWebSocket<ProactiveFeedNotification>({
    connectLogMessage: '[WebSocket] Connected for proactive feed',
    notificationEvent: 'proactive_feed_notification',
    receiveLogMessage: '[WebSocket] Received proactive feed notification:',
    subscribeEvent: 'subscribe_proactive_feed_notification',
    subscribeFailureLogMessage:
      '[WebSocket] Failed to subscribe proactive feed notifications:',
    unsubscribeEvent: 'unsubscribe_proactive_feed_notification',
  })
