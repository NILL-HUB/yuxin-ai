import { ref } from 'vue'
import type { PrivacyScope } from '@/shared/models/privacy'

/**
 * 隐私解锁令牌（短时、按 scope 隔离）。
 *
 * - 存 sessionStorage：关闭标签页即失效；服务端仍按 10 分钟 TTL 兜底。
 * - 只保存 token/过期时间，不保存任何明文记忆内容。
 */
type UnlockRecord = {
  token: string
  expires_at: number | null
}

const STORAGE_KEY = 'yujianwo-privacy-unlock'

const readAll = (): Partial<Record<PrivacyScope, UnlockRecord>> => {
  if (typeof window === 'undefined') return {}
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY)
    return raw ? (JSON.parse(raw) as Partial<Record<PrivacyScope, UnlockRecord>>) : {}
  } catch {
    return {}
  }
}

const state = ref<Partial<Record<PrivacyScope, UnlockRecord>>>(readAll())

/** 当前账号是否设置了隐私密码（由账号/记忆页加载时同步，供会话打码复用）。 */
export const privacyEnabled = ref(false)

export const setPrivacyEnabled = (enabled: boolean) => {
  privacyEnabled.value = Boolean(enabled)
}

const persist = () => {
  if (typeof window === 'undefined') return
  try {
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(state.value))
  } catch {
    // sessionStorage 不可用：仅保留内存态
  }
}

export const setPrivacyUnlock = (
  scope: PrivacyScope,
  token: string,
  expiresAt: number | null,
) => {
  state.value = { ...state.value, [scope]: { token, expires_at: expiresAt } }
  persist()
}

export const getPrivacyToken = (scope: PrivacyScope): string => {
  const item = state.value[scope]
  if (!item?.token) return ''
  if (item.expires_at && item.expires_at * 1000 <= Date.now()) {
    clearPrivacyUnlock(scope)
    return ''
  }
  return item.token
}

export const clearPrivacyUnlock = (scope?: PrivacyScope) => {  if (!scope) {
    state.value = {}
  } else {
    const next = { ...state.value }
    delete next[scope]
    state.value = next
  }
  persist()
}

export const privacyHeaders = (scope: PrivacyScope): Record<string, string> => {
  const token = getPrivacyToken(scope)
  return token ? { 'X-Privacy-Token': token } : {}
}
