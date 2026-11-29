import { get, post, put } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'

export interface DesktopClientConfigPayload {
  /** 桌面端连接地址（http(s):// 开头；空表示与当前服务器同源） */
  api_origin: string
  /** 更新包托管地址（electron-builder generic provider 的 base url；空表示未配置） */
  update_feed_url: string
  /** 是否向客户端推送更新（关闭后客户端静默跳过检查） */
  update_enabled: boolean
  /** 是否在 Web 端展示客户端下载入口 */
  download_enabled: boolean
  /** 桌面安装包直链（空 = 从 update_feed_url 的 latest.yml 解析） */
  desktop_download_url: string
  desktop_version: string
  /** Android APK 直链（空 = 不展示 Android 下载） */
  android_download_url: string
  android_version: string
  /** 是否向 App 下发更新（与桌面推送互相独立） */
  app_update_enabled: boolean
  /** App 发布目录（目录下需有 latest.json + apk；与桌面 update_feed_url 分开） */
  app_update_feed_url: string
  /** App 图标地址（空 = 用内置桌面同款图标） */
  app_icon_url: string
  /** 桌面端下载入口图标地址（空 = 用内置图标） */
  desktop_icon_url: string
  /** 发布说明（App 更新提示展示） */
  release_notes: string
}

/** 检查更新包目录的结果（读上游 latest.yml 解析） */
export interface DesktopUpdateCheckResult {
  ok: boolean
  feed_url?: string
  latest_url?: string
  latest_version?: string
  release_notes?: string
  release_date?: string
  package_path?: string
  /** 拉取失败时的原因摘要 */
  detail?: string
}

export const getDesktopClientConfig = async (): Promise<DesktopClientConfigPayload> => {
  const response = await get<BaseResponse<{ configs: DesktopClientConfigPayload }>>('/admin/desktop-client-config')
  return response.data.configs
}

export const saveDesktopClientConfig = async (
  configs: DesktopClientConfigPayload,
): Promise<DesktopClientConfigPayload> => {
  const response = await put<BaseResponse<{ configs: DesktopClientConfigPayload }>>('/admin/desktop-client-config', {
    body: { configs },
  })
  return response.data.configs
}

/** 检查更新包目录下是否有可下发的版本（不修改任何状态） */
export const checkDesktopUpdate = async (): Promise<DesktopUpdateCheckResult> => {
  const response = await post<BaseResponse<DesktopUpdateCheckResult>>('/admin/desktop-update/check')
  return response.data
}
