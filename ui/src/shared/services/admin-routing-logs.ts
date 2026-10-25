import { get, post } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import type {
  AdminRoutingLogFilters,
  AdminRoutingLogListResponse,
  RoutingLogDistributionResponse,
  RoutingLogStatsOverview,
  RoutingLogTrendResponse,
} from '@/shared/models/admin-routing-log'

export const listAdminRoutingLogs = async (
  params: AdminRoutingLogFilters,
): Promise<AdminRoutingLogListResponse> => {
  const response = await get<BaseResponse<AdminRoutingLogListResponse>>(
    '/admin/routing-logs',
    { params },
  )
  return response.data
}

export type { RoutingLogStatsOverview } from '@/shared/models/admin-routing-log'

export type RoutingLogSettings = {
  retention_days: number
  redaction_enabled: boolean
  default_retention_days: number
  min_retention_days: number
  max_retention_days: number
}

export const getRoutingLogSettings = async (): Promise<RoutingLogSettings> => {
  const response = await get<BaseResponse<RoutingLogSettings>>(
    '/admin/routing-logs/retention',
  )
  return response.data
}

export const updateRoutingLogSettings = async (payload: {
  retention_days: number
  redaction_enabled: boolean
}): Promise<RoutingLogSettings> => {
  const response = await post<BaseResponse<RoutingLogSettings>>(
    '/admin/routing-logs/retention',
    { body: payload },
  )
  return response.data
}

export type RoutingLogStatsParams = {
  start_at?: string
  end_at?: string
  status?: string
  invoke_from?: string
}

export const getRoutingLogStats = async (
  params: RoutingLogStatsParams = {},
): Promise<RoutingLogStatsOverview> => {
  const response = await get<BaseResponse<RoutingLogStatsOverview>>(
    '/admin/routing-logs/stats',
    { params },
  )
  return response.data
}

export type RoutingLogTrendParams = {
  start_at?: string
  end_at?: string
  granularity?: 'day' | 'hour'
  status?: string
  invoke_from?: string
}

export const getRoutingLogTrend = async (
  params: RoutingLogTrendParams = {},
): Promise<RoutingLogTrendResponse> => {
  const response = await get<BaseResponse<RoutingLogTrendResponse>>(
    '/admin/routing-logs/trend',
    { params },
  )
  return response.data
}

export type RoutingLogDistributionParams = {
  start_at?: string
  end_at?: string
  dimension?: string
  limit?: number
}

export const getRoutingLogDistribution = async (
  params: RoutingLogDistributionParams = {},
): Promise<RoutingLogDistributionResponse> => {
  const response = await get<BaseResponse<RoutingLogDistributionResponse>>(
    '/admin/routing-logs/distribution',
    { params },
  )
  return response.data
}
