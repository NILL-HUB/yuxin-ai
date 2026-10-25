import storage from '@/shared/utils/storage'

const DEV_ACCESS_TOKEN =
  'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiI0ZjkzYmViMy0xODQ5LTRmNzYtODgwNC1hYjM2ODE2MDkxYjcifQ.-KfeCdzSIpqJrkGssGOa47AUUcNwfF9lsl-4_ZExXXc'

export const CREDENTIAL_STORAGE_KEY = 'credential'

export type CredentialLike = {
  access_token?: string | null
  expire_at?: number | null
}

type EffectiveAccessTokenOptions = {
  allowDevFallback?: boolean
}

const isDevAccessTokenFallbackEnabled = () => {
  return import.meta.env.DEV && import.meta.env.VITE_ENABLE_DEV_ACCESS_TOKEN === 'true'
}

const getCurrentEpochSeconds = () => Math.floor(Date.now() / 1000)

export const getEffectiveAccessToken = (
  accessToken?: string | null,
  options: EffectiveAccessTokenOptions = {},
): string => {
  const normalizedToken = String(accessToken || '').trim()
  if (normalizedToken) {
    return normalizedToken
  }

  if (options.allowDevFallback && isDevAccessTokenFallbackEnabled()) {
    return DEV_ACCESS_TOKEN
  }

  return ''
}

export const getCredentialAccessToken = (
  credential?: CredentialLike | null,
  options: EffectiveAccessTokenOptions = {},
): string => {
  const accessToken = getEffectiveAccessToken(credential?.access_token, options)
  if (!accessToken) {
    return ''
  }

  if (options.allowDevFallback && !credential?.access_token) {
    return accessToken
  }

  const expireAt = Number(credential?.expire_at || 0)
  if (!expireAt || expireAt <= getCurrentEpochSeconds()) {
    return ''
  }

  return accessToken
}

const decodeJwtPayload = (token: string): Record<string, unknown> | null => {
  const parts = token.split('.')
  if (parts.length < 2) return null

  const base64Url = parts[1].replace(/-/g, '+').replace(/_/g, '/')
  const base64 = base64Url.padEnd(Math.ceil(base64Url.length / 4) * 4, '=')

  try {
    const decoded = decodeURIComponent(
      atob(base64)
        .split('')
        .map((char) => `%${`00${char.charCodeAt(0).toString(16)}`.slice(-2)}`)
        .join(''),
    )
    return JSON.parse(decoded) as Record<string, unknown>
  } catch {
    return null
  }
}

export const getCredentialSessionId = (credential?: CredentialLike | null): string => {
  const accessToken = getCredentialAccessToken(credential)
  if (!accessToken) return ''

  const payload = decodeJwtPayload(accessToken)
  return String(payload?.jti || '').trim()
}

export const isCredentialLoggedIn = (credential?: CredentialLike | null): boolean => {
  return Boolean(getCredentialAccessToken(credential))
}

export const getStoredCredential = (): CredentialLike | null => {
  return storage.get(CREDENTIAL_STORAGE_KEY, null) as CredentialLike | null
}

export const clearStoredCredential = (): void => {
  storage.remove(CREDENTIAL_STORAGE_KEY)
}

export default {
  isLogin: (): boolean => {
    // 1.从LocalStorage中查找授权凭证信息
    const credential = getStoredCredential()

    // 2.判断授权凭证上是否存在有效 access_token，并判断 token 是否过期
    if (!isCredentialLoggedIn(credential)) {
      // 3.账号未登录，定向移除用户端凭证与用户资料，不影响 admin 端凭证
      clearStoredCredential()
      storage.remove('account')
      return false
    }
    // 4.满足所有条件，返回true
    return true
  },
}
