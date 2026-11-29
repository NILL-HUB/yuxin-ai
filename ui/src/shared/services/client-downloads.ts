import { get } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'

/** 单个平台的下载信息；available=false 时前端不展示该平台。 */
export type ClientDownloadPlatform = {
  available: boolean
  url: string
  version: string
  /** 安装包字节数；0 表示未知 */
  size: number
  /** config = 后台直链；latest_yml = 从更新包目录解析 */
  source: string
  /** admin 可配置的图标地址；空则用内置图标 */
  icon_url?: string
}

export type ClientDownloads = {
  enabled: boolean
  desktop: ClientDownloadPlatform
  android: ClientDownloadPlatform
}

export const getClientDownloads = () => {
  return get<BaseResponse<ClientDownloads>>('/client-downloads')
}
