import { type BaseResponse } from '@/shared/models/base'

export type OAuthBindingItem = {
  provider: string
  bound: boolean
  bound_at: number
}

export type AccountDeviceInfo = {
  client_kind?: 'desktop' | 'mobile' | 'tablet' | 'web' | 'unknown' | string
  browser?: { name?: string; version?: string }
  os?: { name?: string; version?: string }
  device_model?: string
}

export type AccountSessionItem = AccountDeviceInfo & {
  id: string
  current: boolean
  legacy: boolean
  device_name: string
  user_agent: string
  ip: string
  location: string
  created_at: number
  last_active_at: number
  expires_at: number
}

export type AccountLoginHistoryItem = AccountDeviceInfo & {
  id: string
  current: boolean
  legacy: boolean
  device_name: string
  user_agent: string
  ip: string
  location: string
  status: 'active' | 'revoked' | 'expired' | 'legacy'
  unusual_ip: boolean
  created_at: number
  last_active_at: number
  expires_at: number
  revoked_at: number
}

// 获取当前登录账号响应结构
export type GetCurrentUserResponse = BaseResponse<{
  id: string
  name: string
  /** 登录用户名（支持中文）；OAuth-only 账号可能为空 */
  username: string
  /** 用户ID：注册随机分配，可在设置里改为 6~32 位数字（首位非 0），可替代用户名登录 */
  user_no: string
  /** 用户ID下次可修改时间戳（0=当前可改；自然月限一次） */
  user_no_next_change_at: number
  email: string
  email_verified: boolean
  phone: string
  phone_verified: boolean
  avatar: string
  last_login_ip: string
  last_login_location: string
  last_login_at: number
  created_at: number
  password_set: boolean
  /** 账号级主题；null 表示从未显式选择过（保留本地缓存） */
  theme?: 'barbie' | 'barbie-dark' | null
  privacy_enabled?: boolean
  oauth_bindings: OAuthBindingItem[]
}>

export type GetAccountSessionsResponse = BaseResponse<{
  session_capable: boolean
  current_session_id: string | null
  sessions: AccountSessionItem[]
}>

export type GetAccountLoginHistoryResponse = BaseResponse<{
  history: AccountLoginHistoryItem[]
  total: number
  current_page: number
  page_size: number
}>
