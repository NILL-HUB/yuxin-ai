import { get } from '@/utils/request'
import type { BaseResponse } from '@/models/base'

export interface UserGoalItem {
  id: string
  title: string
  description: string
  status: 'active' | 'paused' | 'completed' | 'archived'
  target_date: string | null
  last_progress_at: string | null
  created_at: string | null
}

export const listGoals = (params: { status?: string; limit?: number } = {}) => {
  return get<BaseResponse<{ list: UserGoalItem[] }>>('/goals', { params })
}
