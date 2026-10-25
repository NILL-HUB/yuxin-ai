import { del, get, post } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import type {
  GetRecycleBinRequest,
  RecycleBinPageData,
  RecycleBinPageResponse,
} from '@/shared/models/recycle-bin'

/**
 * 获取回收站条目列表，并解包接口返回的 data 字段。
 */
export const listRecycleBin = async (
  req: GetRecycleBinRequest,
): Promise<RecycleBinPageData> => {
  const response = await get<RecycleBinPageResponse>('/admin/recycle-bin', { params: req })
  return response.data
}

/**
 * 恢复回收站条目（按删除时的快照重建原资源）。
 */
export const restoreRecycleBinItem = async (id: number): Promise<void> => {
  await post<BaseResponse<unknown>>(`/admin/recycle-bin/${id}/restore`)
}

export type PurgeRecycleBinResult = {
  id: number
  resource_type: string
  resource_name: string
  released_bytes: number
}

/**
 * 管理员主动彻底删除回收站条目（不可恢复），立即释放云端容量。
 */
export const purgeRecycleBinItem = async (
  id: number,
): Promise<PurgeRecycleBinResult> => {
  const response = await del<BaseResponse<PurgeRecycleBinResult>>(
    `/admin/recycle-bin/${id}`,
  )
  return response.data
}

export type CleanupExpiredResult = {
  purged: number
  failed: number
  total: number
  cleaned: number
}

/**
 * 一键清理：先销毁已到期 pending，再移除 expired 记录。
 */
export const cleanupExpiredRecycleBin = async (): Promise<CleanupExpiredResult> => {
  const response = await del<BaseResponse<CleanupExpiredResult>>('/admin/recycle-bin/expired')
  return response.data
}

export type RecycleBinOverviewData = {
  total: number
  pending_total: number
  by_status: Array<{ name: string; count: number }>
  by_resource_type: Array<{ name: string; count: number }>
  by_deleted_by_type: Array<{ name: string; count: number }>
}

export type GetRecycleBinOverviewRequest = {
  resource_type?: string
  status?: string
  search_word?: string
  deleted_by_type?: string
}

export const getRecycleBinOverview = async (
  req: GetRecycleBinOverviewRequest = {},
): Promise<RecycleBinOverviewData> => {
  const response = await get<BaseResponse<RecycleBinOverviewData>>('/admin/recycle-bin/overview', {
    params: req,
  })
  return response.data
}
