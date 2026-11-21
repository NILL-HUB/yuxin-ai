import type { AgentNotification } from '@/shared/models/agent-notification'
import { createNotificationWebSocket } from '@/shared/hooks/use-notification-websocket'

export const useAgentNotificationWebSocket = createNotificationWebSocket<AgentNotification>({
  notificationEvent: 'agent_notification',
  receiveLogMessage: '[WebSocket] Received agent notification:',
  subscribeFailureLogMessage: '[WebSocket] Failed to subscribe agent notifications:',
})
