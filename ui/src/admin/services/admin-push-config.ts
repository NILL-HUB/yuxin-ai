import { get, post, put } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'

export type PushProvider = 'getui' | 'umeng'

export interface GetuiConfigPayload {
  app_id: string
  app_key: string
  app_secret: string
  master_secret: string
}

export interface UmengConfigPayload {
  app_key: string
  app_master_secret: string
  production_mode: boolean
}

export interface WebPushConfigPayload {
  enabled: boolean
  subject: string
  public_key: string
  private_key: string
}

export interface PushConfigPayload {
  enabled: boolean
  primary_provider: PushProvider
  fallback_enabled: boolean
  getui: GetuiConfigPayload
  umeng: UmengConfigPayload
  webpush: WebPushConfigPayload
}

export interface PushTestResult {
  ok: boolean
  detail?: string
}

// 读取系统推送配置（密钥字段返回掩码 ******）
export const getPushConfig = async (): Promise<PushConfigPayload> => {
  const response = await get<BaseResponse<{ configs: PushConfigPayload }>>('/admin/push-config')
  return response.data.configs
}

// 保存系统推送配置（密钥字段留空或传掩码表示不修改）
export const savePushConfig = async (configs: PushConfigPayload): Promise<PushConfigPayload> => {
  const response = await put<BaseResponse<{ configs: PushConfigPayload }>>('/admin/push-config', {
    body: { configs },
  })
  return response.data.configs
}

// 联调：向指定令牌发一条测试推送
export const testPushSend = async (
  provider: PushProvider,
  deviceToken: string,
): Promise<PushTestResult> => {
  const response = await post<BaseResponse<PushTestResult>>('/admin/push-config/test', {
    body: { provider, device_token: deviceToken },
  })
  return response.data
}

// 生成/轮换 Web Push VAPID 密钥（rotate=true 会让既有浏览器订阅全部失效）
export const rotateVapidKeys = async (
  rotate: boolean,
): Promise<{ public_key: string; rotated: boolean }> => {
  const response = await post<BaseResponse<{ public_key: string; rotated: boolean }>>(
    '/admin/push-config/vapid',
    { body: { rotate } },
  )
  return response.data
}
