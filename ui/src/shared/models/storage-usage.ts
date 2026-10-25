import { type BaseResponse } from '@/shared/models/base'

export type StorageUsageCloud = {
  file_center_bytes: number
  file_center_count: number
  knowledge_bytes: number
  knowledge_count: number
  other_bytes: number
  unaccounted_bytes: number
}

export type StorageUsageLocal = {
  device_id: string
  available: boolean
  knowledge_bytes: number
  knowledge_count: number
  other_bytes: number
}

// 用户端存储用量概览（云端配额 + 本机磁盘拆分）。
// cloud/local 为新增字段，旧调用方只读顶层 4 个字段仍然兼容。
export type StorageUsage = {
  total_bytes: number
  used_bytes: number
  remaining_bytes: number
  usage_percent: number
  cloud?: StorageUsageCloud
  local?: StorageUsageLocal
}

// 接口响应：返回完整信封，调用方需按 resp.data 取值
export type GetStorageUsageResponse = BaseResponse<StorageUsage>