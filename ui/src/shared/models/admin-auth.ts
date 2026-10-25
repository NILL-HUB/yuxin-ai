import { type BaseResponse } from '@/shared/models/base'
import { type AdminProfile } from '@/shared/stores/admin'

export type AdminCredentialData = {
  access_token: string
  expire_at: number
}

export type AdminLoginData = AdminCredentialData & {
  admin_access_token?: string
  admin_user: AdminProfile
}

export type AdminLoginResponse = BaseResponse<AdminLoginData>

export type AdminMeResponse = BaseResponse<AdminProfile>
