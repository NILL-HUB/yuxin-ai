import type { DocumentIndexNotification } from '@/shared/models/notification'
import { createNotificationWebSocket } from '@/shared/hooks/use-notification-websocket'

export const useDocumentIndexNotificationWebSocket = createNotificationWebSocket<DocumentIndexNotification>({
  connectLogMessage: '[WebSocket] Connected',
  notificationEvent: 'document_index_notification',
  receiveLogMessage: '[WebSocket] Received notification:',
  subscribeEvent: 'subscribe_document_index_notification',
  subscribeFailureLogMessage: '[WebSocket] Failed to subscribe document notifications:',
  unsubscribeEvent: 'unsubscribe_document_index_notification',
})
