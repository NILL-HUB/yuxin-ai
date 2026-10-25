import { get, post } from '@/shared/utils/request'
import storage from '@/shared/utils/storage'
import { ADMIN_CREDENTIAL_STORAGE_KEY, clearStoredAdminCredential } from '@/shared/utils/admin-auth'
import { useAdminStore } from '@/shared/stores/admin'
import { type BaseResponse } from '@/shared/models/base'
import { type AdminLoginResponse, type AdminMeResponse } from '@/shared/models/admin-auth'
import { syncAdminThemeFromServer } from '@/shared/theme'

export const adminLogin = async (identifier: string, password: string) => {
  const response = await post<AdminLoginResponse>('/admin/auth/login', {
    body: { identifier, password },
  })
  storage.set(ADMIN_CREDENTIAL_STORAGE_KEY, {
    access_token: response.data.admin_access_token || response.data.access_token,
    expire_at: response.data.expire_at,
  })
  useAdminStore().update(response.data.admin_user)
  // 管理员主题跟随账号：登录后立即回填本地
  syncAdminThemeFromServer(response.data.admin_user?.theme)
  return response
}

export const getCurrentAdmin = async () => {
  const response = await get<AdminMeResponse>('/admin/auth/me')
  useAdminStore().update(response.data)
  syncAdminThemeFromServer(response.data?.theme)
  return response
}

/** 更新管理员主题（跨设备跟随；管理端端点，与用户账号主题分离） */
export const updateAdminTheme = (theme: string) =>
  post<BaseResponse<{ theme: string }>>('/admin/auth/theme', { body: { theme } })

export const adminChangePassword = async (currentPassword: string, newPassword: string) => {
  return await post<AdminMeResponse>('/admin/auth/password', {
    body: { current_password: currentPassword, new_password: newPassword },
  })
}

export const adminLogout = async () => {
  const response = await post<BaseResponse<Record<string, never>>>('/admin/auth/logout')
  clearStoredAdminCredential()
  useAdminStore().clear()
  return response
}
