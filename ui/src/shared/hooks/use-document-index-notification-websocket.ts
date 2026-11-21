import type { DocumentIndexNotification } from '@/shared/models/notification'
import { createNotificationWebSocket } from '@/shared/hooks/use-notification-websocket'

export const useDocumentIndexNotificationWebSocket = createNotificationWebSocket<DocumentIndexNotification>({
  notificationEvent: 'document_index_notification',
  receiveLogMessage: '[WebSocket] Received notification:',
  subscribeFailureLogMessage: '[WebSocket] Failed to subscribe document notifications:',
})
