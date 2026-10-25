import { get, post } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import type {
  AdminRoutingOptimizationSuggestion,
  AdminRoutingQualityFeedback,
  AdminRoutingQualityMetrics,
  CreateAdminRoutingQualityFeedbackRequest,
} from '@/shared/models/admin-routing-quality'

export const createAdminRoutingQualityFeedback = async (
  data: CreateAdminRoutingQualityFeedbackRequest,
): Promise<AdminRoutingQualityFeedback> => {
  const response = await post<BaseResponse<AdminRoutingQualityFeedback>>(
    '/admin/routing-quality/feedback',
    {
      body: data,
    },
  )
  return response.data
}

export const listAdminRoutingQualityFeedback = async (params?: {
  routing_log_id?: string
  source?: string
  page?: number
  page_size?: number
}): Promise<AdminRoutingQualityFeedback[]> => {
  const response = await get<BaseResponse<AdminRoutingQualityFeedback[]>>(
    '/admin/routing-quality/feedback',
    {
      params,
    },
  )
  return response.data
}

export const getAdminRoutingQualityMetrics = async (params?: {
  start_at?: string
  end_at?: string
}): Promise<AdminRoutingQualityMetrics> => {
  const response = await get<BaseResponse<AdminRoutingQualityMetrics>>(
    '/admin/routing-quality/metrics',
    {
      params,
    },
  )
  return response.data
}

export const listAdminRoutingQualitySuggestions = async (): Promise<
  AdminRoutingOptimizationSuggestion[]
> => {
  const response = await get<BaseResponse<AdminRoutingOptimizationSuggestion[]>>(
    '/admin/routing-quality/suggestions',
  )
  return response.data
}
