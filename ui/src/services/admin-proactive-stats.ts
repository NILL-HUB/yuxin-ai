import { get } from '@/utils/request'
import type { BaseResponse } from '@/models/base'

export interface AdminProactiveStats {
  days: number
  total: number
  by_decision: Record<string, number>
  shadow: number
  active_users: number
  by_kind: Array<{ kind: string; count: number }>
}

export const getAdminProactiveStats = (days = 7) => {
  return get<BaseResponse<AdminProactiveStats>>('/admin/proactive-stats', {
    params: { days },
  })
}
