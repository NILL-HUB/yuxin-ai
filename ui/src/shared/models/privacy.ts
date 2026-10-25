// 隐私密码（记忆锁 / 机密明文查看）前端类型。
export type PrivacyScope = 'memory' | 'secret_reveal'

export type PrivacyStatus = {
  enabled: boolean
  pin_set_at: number | null
  locked_until: number | null
}

export type PrivacyVerifyResult = {
  enabled: boolean
  token: string
  scope: PrivacyScope
  expires_at: number | null
}
