/**
 * 会话「进行中 run」探测（进入会话时恢复工作步骤的唯一入口）。
 *
 * 为什么需要：本端发起的流只存在于内存（SSE 连接）。刷新页面、从组件跳到会话页、
 * 换设备打开同一会话时，历史接口只返回已落库消息，进行中的步骤无处可查——表现是
 * 「用户消息 + 空助手卡，但全局状态显示还在工作」。
 *
 * 所有对话入口统一通过 `useExternalRunStream` 的 `probeActiveRun` 选项接入本函数，
 * 不要在页面里各写一份探测。
 */
import { getConversationActiveRun } from '@/shared/services/assistant-agent'

/** 视为「仍在进行」的 run 状态（与后端 TERMINAL_STATUSES 互补）。 */
export const ACTIVE_RUN_STATUSES = ['queued', 'running', 'paused'] as const

export interface ProbedRun {
  runId: string
  messageId: string
}

/** 查询会话当前进行中的 run；无活跃/失败/非进行态一律返回 null。 */
export const probeConversationActiveRun = async (
  conversationId: string,
): Promise<ProbedRun | null> => {
  const cid = String(conversationId || '').trim()
  if (!cid) return null
  try {
    const resp = await getConversationActiveRun(cid)
    const run = resp.data?.run
    if (!run?.run_id) return null
    if (!ACTIVE_RUN_STATUSES.includes(run.status as (typeof ACTIVE_RUN_STATUSES)[number])) {
      return null
    }
    return { runId: String(run.run_id), messageId: String(run.message_id || '') }
  } catch {
    // 探测失败按「无进行中任务」处理，不影响历史展示
    return null
  }
}
