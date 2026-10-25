/**
 * 流式轮次的会话归属判定（单一权威）。
 *
 * 背景：`assistantAgentChatLoading` 是全局单值——只要有一轮在跑，全站都发不出消息
 * （历史行为）。用户切换/新建会话后旧轮次仍在后台收尾（已放弃展示），此时新会话
 * 必须能立即提问；而**同一会话内**仍要禁止并发，避免消息交叉与重复扣费。
 */

export type ShouldBlockSubmitInput = {
  /** 是否仍有轮次在跑（useAssistantAgentChat 的 loading） */
  isChatLoading: boolean
  /** 当前仍在展示的轮次标识（0 = 无活跃轮次） */
  activeRequestId: number
  /** 活跃轮次所属会话（新会话首轮为空串，收到服务端 conversation_id 后同步） */
  activeConversationId: string
  /** 当前选中的会话 */
  selectedConversationId: string
}

/** 是否应拦截本次提交：仅当**当前会话**仍有未结束的轮次时为真。 */
export const shouldBlockSubmit = ({
  isChatLoading,
  activeRequestId,
  activeConversationId,
  selectedConversationId,
}: ShouldBlockSubmitInput): boolean => {
  if (!isChatLoading || activeRequestId === 0) return false
  return activeConversationId === selectedConversationId
}
