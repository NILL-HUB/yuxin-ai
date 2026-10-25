// 用户侧机密记忆读取确认 API（首页助手 SSE 的 memory_confirmation_required 卡片）。
// 管理端对应端点位于 services/admin-agents.ts（/admin/agents/<id>/memory/confirmations/*）。
import { type BaseResponse } from '@/shared/models/base'
import { type MemoryConfirmation } from '@/shared/models/memory-confirmation'
import { get, post } from '@/shared/utils/request'
import { privacyHeaders } from '@/shared/stores/privacy'

const secretAuth = () => ({ headers: privacyHeaders('secret_reveal') })

export const getMemoryConfirmation = (id: string) => {
  return get<BaseResponse<MemoryConfirmation>>(`/memory/confirmations/${id}`, {
    ...secretAuth(),
  })
}

export const confirmMemoryConfirmation = (id: string) => {
  return post<BaseResponse<MemoryConfirmation>>(`/memory/confirmations/${id}/confirm`, {
    ...secretAuth(),
  })
}

export const cancelMemoryConfirmation = (id: string) => {
  return post<BaseResponse<MemoryConfirmation>>(`/memory/confirmations/${id}/cancel`, {
    ...secretAuth(),
  })
}
