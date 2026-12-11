// 会话级运行任务（任务坞）：主任务 / 子代理 / 终端 / 待审批。
import type { BaseResponse } from '@/shared/models/base'
import { get, post } from '@/shared/utils/request'

export type RunningTaskKind = 'chat_run' | 'subtask' | 'terminal' | 'confirmation'
export type RunningTaskAction = 'suspend' | 'resume' | 'cancel'

export interface RunningTaskItem {
  id: string
  kind: RunningTaskKind
  title: string
  status: string
  started_at: number
  conversation_id: string
  message_id: string
  parent_id: string
  suspendable: boolean
  resumable: boolean
  cancellable: boolean
  detail: Record<string, unknown>
}

/** 列出当前会话的运行任务。 */
export const listRunningTasks = (conversationId: string) => {
  return get<BaseResponse<{ items: RunningTaskItem[] }>>(
    `/assistant-agent/conversations/${conversationId}/running-tasks`,
  )
}

/** 账号级运行任务汇总项：每个会话一条「当前在跑什么」。 */
export interface AccountRunningSession {
  conversation_id: string
  title: string
  task: string
  status: string
  started_at: number
  task_count: number
}

export interface AccountRunningTasks {
  sessions: AccountRunningSession[]
  running_conversation_count: number
  running_task_count: number
}

/** 账号级运行任务汇总（桌面组件收起态状态栏 / 悬停列表）。 */
export const listAccountRunningTasks = () => {
  return get<BaseResponse<AccountRunningTasks>>('/assistant-agent/running-tasks')
}

/** 挂起 / 恢复 / 终止一个运行任务。 */
export const operateRunningTask = (
  conversationId: string,
  kind: RunningTaskKind,
  taskId: string,
  action: RunningTaskAction,
) => {
  return post<BaseResponse<{ ok: boolean; status?: string; error?: string; note?: string }>>(
    `/assistant-agent/conversations/${conversationId}/running-tasks/${kind}/${encodeURIComponent(taskId)}/${action}`,
  )
}

/** 继续一个已结束的子任务（在它的子会话里发起新一轮执行）。 */
export const resumeSubtask = (conversationId: string, taskId: string, instruction = '') => {
  return post<
    BaseResponse<{ ok: boolean; run_id?: string; conversation_id?: string; error?: string }>
  >(`/conversations/${conversationId}/tasks/${encodeURIComponent(taskId)}/resume`, {
    body: { instruction },
  })
}

/** 给子任务追加消息（运行中排队，任务结束后由「继续」消费）。 */
export const queueSubtaskMessage = (
  conversationId: string,
  taskId: string,
  message: string,
) => {
  return post<BaseResponse<{ ok: boolean; queued?: number; error?: string }>>(
    `/conversations/${conversationId}/tasks/${encodeURIComponent(taskId)}/messages`,
    { body: { message } },
  )
}
