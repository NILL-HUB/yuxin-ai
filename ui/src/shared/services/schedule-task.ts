import { del, get, post, put } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'

export type IntervalConfig = {
  unit: 'month' | 'week' | 'day' | 'hour' | 'minute'
  every: number
  day_of_month?: number
  day_of_week?: number
  hours?: number
  minutes?: number
}

export type ScheduleTriggerType = 'cron' | 'interval' | 'once'

export type ScheduleTaskItem = {
  id: string
  name: string
  prompt: string
  app_id: string | null
  admin_agent_id: string | null
  task_type: 'app_execution' | 'assistant_chat' | 'admin_agent_chat' | 'admin_agent_execution'
  input_params: Record<string, unknown>
  trigger_type: ScheduleTriggerType
  cron_expression: string
  cron_humanized: string
  interval_config: IntervalConfig | Record<string, never>
  run_at: number | null
  enabled: boolean
  status: string
  description: string
  desktop_device_id?: string | null
  /** 归属类型：user（用户任务）/ admin（平台任务）；管理端全局列表补充 */
  owner_type?: 'user' | 'admin'
  account_id?: string | null
  owner_name?: string | null
  run_count: number
  last_run_at: number | null
  last_run_status: string | null
  last_result: string | null
  next_run_at: number | null
  created_at: number
  updated_at: number
}

export type ScheduleTaskRunItem = {
  id: string
  schedule_task_id: string
  status: string
  trigger_source: string
  started_at: number
  finished_at: number | null
  duration_seconds: number
  result_summary: string | null
  result_data: Record<string, unknown>
  error_message: string | null
}

export type ScheduleParseResult = {
  trigger_type: ScheduleTriggerType
  cron_expression: string
  cron_humanized: string
  run_at: number | null
  task_name: string
  prompt: string
  missing_fields: string[]
}

const scheduleTaskBasePath = (admin: boolean) => (admin ? '/admin/schedule-tasks' : '/schedule-tasks')

export const listScheduleTasks = (
  page = 1,
  pageSize = 20,
  admin = false,
  agentId?: string,
  scope?: 'all' | 'admin' | 'user',
  userEnabledOnly?: boolean,
  userKeyword?: string,
) =>
  get<BaseResponse<{ items: ScheduleTaskItem[]; total: number }>>(scheduleTaskBasePath(admin), {
    params: {
      page,
      page_size: pageSize,
      ...(agentId ? { agent_id: agentId } : {}),
      ...(admin && scope ? { scope } : {}),
      ...(admin && userEnabledOnly ? { user_enabled_only: true } : {}),
      ...(admin && userKeyword?.trim() ? { user_keyword: userKeyword.trim() } : {}),
    },
  })

export const createScheduleTask = (
  body: {
    name: string
    prompt: string
    cron_expression?: string
    cron_humanized?: string
    description?: string
    trigger_type?: ScheduleTriggerType
    interval_config?: IntervalConfig | Record<string, never>
    run_at?: number | null
    app_id?: string | null
    admin_agent_id?: string | null
    task_type?: 'app_execution' | 'assistant_chat' | 'admin_agent_chat' | 'admin_agent_execution'
    input_params?: Record<string, unknown>
    desktop_device_id?: string | null
  },
  admin = false,
) => post<BaseResponse<ScheduleTaskItem>>(scheduleTaskBasePath(admin), { body })

export const updateScheduleTask = (
  id: string,
  body: Partial<{ name: string; prompt: string; cron_expression: string; cron_humanized: string; description: string; enabled: boolean; trigger_type: ScheduleTriggerType; interval_config: IntervalConfig | Record<string, never>; run_at: number | null; app_id: string | null; admin_agent_id: string | null; task_type: 'app_execution' | 'assistant_chat' | 'admin_agent_chat' | 'admin_agent_execution'; input_params: Record<string, unknown>; desktop_device_id: string | null }>,
  admin = false,
) => put<BaseResponse<ScheduleTaskItem>>(`${scheduleTaskBasePath(admin)}/${id}`, { body })

export const deleteScheduleTask = (id: string, admin = false, retentionDays?: number) =>
  del<BaseResponse<{ id: string }>>(`${scheduleTaskBasePath(admin)}/${id}`, {
    body: retentionDays ? { retention_days: retentionDays } : undefined,
  })

export const enableScheduleTask = (id: string, enabled: boolean, admin = false) =>
  post<BaseResponse<ScheduleTaskItem>>(`${scheduleTaskBasePath(admin)}/${id}/enable`, { body: { enabled } })

export const runScheduleTaskNow = (id: string, admin = false) =>
  post<BaseResponse<ScheduleTaskRunItem>>(`${scheduleTaskBasePath(admin)}/${id}/run-now`, { body: {} })

export const listScheduleTaskRuns = (id: string, page = 1, pageSize = 20, admin = false) =>
  get<BaseResponse<{ items: ScheduleTaskRunItem[]; total: number }>>(`${scheduleTaskBasePath(admin)}/${id}/runs`, {
    params: { page, page_size: pageSize },
  })

export const parseScheduleIntent = (input: string, history?: Array<{ user: string; assistant: string }>, admin = false) =>
  post<BaseResponse<ScheduleParseResult>>(`${scheduleTaskBasePath(admin)}/parse`, { body: { input, history: history || [] } })

export const rejectScheduleSuggestion = (fingerprint: string, admin = false) =>
  post<BaseResponse<{ fingerprint: string }>>(`${scheduleTaskBasePath(admin)}/reject-suggestion`, { body: { fingerprint } })

export const humanizeScheduleCron = (cronExpression: string, admin = false) =>
  post<BaseResponse<{ cron_humanized: string }>>(`${scheduleTaskBasePath(admin)}/humanize`, {
    body: { cron_expression: cronExpression },
  })
