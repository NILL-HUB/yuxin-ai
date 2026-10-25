import { get } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import type {
  AdminMessageFeedbackPage,
  AdminTaskQualityDistributionItem,
  AdminTaskQualityEpisodePage,
  AdminTaskQualityOverview,
  AdminTaskQualityTrendPoint,
} from '@/shared/models/admin-quality-insight'

export type QualityRangeParams = { start_at?: string; end_at?: string }

export const getAdminTaskQualityOverview = async (
  params?: QualityRangeParams,
): Promise<AdminTaskQualityOverview> => {
  const response = await get<BaseResponse<AdminTaskQualityOverview>>(
    '/admin/routing-quality/task-episodes/overview',
    { params },
  )
  return response.data
}

export const getAdminTaskQualityTrend = async (
  params?: QualityRangeParams & { bucket?: 'day' | 'hour' },
): Promise<AdminTaskQualityTrendPoint[]> => {
  const response = await get<BaseResponse<AdminTaskQualityTrendPoint[]>>(
    '/admin/routing-quality/task-episodes/trend',
    { params },
  )
  return response.data
}

export const getAdminTaskQualityDistribution = async (params: {
  dimension: 'outcome' | 'attribution' | 'task_category'
} & QualityRangeParams): Promise<AdminTaskQualityDistributionItem[]> => {
  const response = await get<BaseResponse<AdminTaskQualityDistributionItem[]>>(
    '/admin/routing-quality/task-episodes/distribution',
    { params },
  )
  return response.data
}

export const listAdminTaskQualityEpisodes = async (params?: {
  outcome?: string
  attribution?: string
  task_category?: string
  current_page?: number
  page_size?: number
} & QualityRangeParams): Promise<AdminTaskQualityEpisodePage> => {
  const response = await get<BaseResponse<AdminTaskQualityEpisodePage>>(
    '/admin/routing-quality/task-episodes',
    { params },
  )
  return response.data
}

export const listAdminMessageFeedback = async (params?: {
  rating?: string
  current_page?: number
  page_size?: number
} & QualityRangeParams): Promise<AdminMessageFeedbackPage> => {
  const response = await get<BaseResponse<AdminMessageFeedbackPage>>(
    '/admin/routing-quality/message-feedback',
    { params },
  )
  return response.data
}
