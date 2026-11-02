import { type BaseResponse } from '@/shared/models/base'

export type RegisterInviteInfo = {
  valid: boolean
  required: boolean
  inviter_name: string
}

export type RegisterInviteInfoResponse = BaseResponse<RegisterInviteInfo>

export type LoginChallengeChannel = {
  type: 'email' | 'phone'
  masked?: string
  email?: string
  phone?: string
}

export type LoginAuthorizationData = {
  access_token?: string
  expire_at?: number
  challenge_required?: boolean
  challenge_id?: string
  challenge_type?: string
  masked_email?: string
  channels?: LoginChallengeChannel[]
  risk_reason?: string
}

// 登录方式开关响应结构
export type LoginMethodsResponse = BaseResponse<{
  email_enabled: boolean
  phone_enabled: boolean
  challenge_enabled: boolean
  invite_required?: boolean
}>

// 统一验证码发送请求参数
export type SendCodePayload = {
  scene: string
  email?: string
  phone?: string
  challenge_id?: string
  channel?: string
}

// 账号密码登录响应结构
export type PasswordLoginResponse = BaseResponse<LoginAuthorizationData>

export type PrepareRegisterResponse = BaseResponse<Record<string, never>>

export type VerifyRegisterResponse = BaseResponse<LoginAuthorizationData>

export type VerifyLoginChallengeResponse = BaseResponse<LoginAuthorizationData>

// 登录挑战验证码发送/重发响应数据：
// 后端 send_login_challenge_code 返回 challenge_id / 实际发送通道 / 目标掩码（如邮箱或手机号的脱敏展示）
export type LoginChallengeCodeData = {
  challenge_id: string
  channel: string
  masked: string
}

export type LoginChallengeCodeResponse = BaseResponse<LoginChallengeCodeData>
