import { del, get, post } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import type {
  GetRecycleBinRequest,
  RecycleBinPageData,
  RecycleBinPageResponse,
} from '@/shared/models/recycle-bin'

/**
 * 获取当前账号回收站条目列表（用户删除 + agent 代删，按身份隔离）。
 */
export const listUserRecycleBin = async (
  req: GetRecycleBinRequest,
): Promise<RecycleBinPageData> => {
  const response = await get<RecycleBinPageResponse>('/space/recycle-bin', { params: req })
  return response.data
}

/**
 * 恢复当前账号回收站条目（agent 代删内容同样可恢复）。
 *
 * @param body 可选：
 *  - `target_path`：自选路径恢复时指定目标目录/文件路径
 *  - `confirm_device_mismatch`：跨设备恢复（非本地删除）确认后置为 true
 */
export const restoreUserRecycleBinItem = async (
  id: number,
  body?: { target_path?: string; confirm_device_mismatch?: boolean },
): Promise<void> => {
  await post<BaseResponse<unknown>>(`/space/recycle-bin/${id}/restore`, { body })
}

export type PurgeUserRecycleBinResult = {
  id: number
  resource_type: string
  resource_name: string
  released_bytes: number
}

/**
 * 用户主动彻底删除回收站条目（不可恢复），立即释放云端容量。
 */
export const purgeUserRecycleBinItem = async (
  id: number,
): Promise<PurgeUserRecycleBinResult> => {
  const response = await del<BaseResponse<PurgeUserRecycleBinResult>>(
    `/space/recycle-bin/${id}`,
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
export const cleanupExpiredUserRecycleBin = async (): Promise<CleanupExpiredResult> => {
  const response = await del<BaseResponse<CleanupExpiredResult>>('/space/recycle-bin/expired')
  return response.data
}

export type UserRecycleBinOverviewData = {
  total: number
  pending_total: number
  /** 回收站待销毁条目占用的云端字节 */
  pending_bytes: number
  /** 账号回收站上限（字节，0 = 未启用） */
  cap_bytes: number
  cap_percent: number
  auto_purge_enabled: boolean
  by_status: Array<{ name: string; count: number }>
  by_resource_type: Array<{ name: string; count: number }>
  by_deleted_by_type: Array<{ name: string; count: number }>
}

export type GetUserRecycleBinOverviewRequest = {
  resource_type?: string
  status?: string
  search_word?: string
  deleted_by_type?: string
}

export const getUserRecycleBinOverview = async (
  req: GetUserRecycleBinOverviewRequest = {},
): Promise<UserRecycleBinOverviewData> => {
  const response = await get<BaseResponse<UserRecycleBinOverviewData>>(
    '/space/recycle-bin/overview',
    { params: req },
  )
  return response.data
}
