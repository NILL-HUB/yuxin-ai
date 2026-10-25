import { get, post } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'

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


export interface UserGoalProgress {
  date: string
  note: string
}

export interface UserGoalDetail extends UserGoalItem {
  progress: UserGoalProgress[]
}

export const getGoal = (id: string) => {
  return get<BaseResponse<UserGoalDetail>>(`/goals/${id}`)
}

export const addGoalProgress = (id: string, note: string) => {
  return post<BaseResponse<UserGoalItem>>(`/goals/${id}/progress`, { body: { note } })
}
