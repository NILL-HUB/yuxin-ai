/**
 * 登录页路径与回跳地址的纯函数（不依赖 vue-router，便于组件/单测直接引用）。
 * 导航副作用在 `login-redirect.ts`，按 realm 分流。
 */

export const LOGIN_PATH = '/auth/login'
export const ADMIN_LOGIN_PATH = '/admin/login'
export const MOBILE_ADMIN_LOGIN_PATH = '/admin/m/login'

export const isLoginPath = (path: string): boolean => {
  return path === LOGIN_PATH || path.startsWith(`${LOGIN_PATH}?`)
}

export const isAdminLoginPath = (path: string): boolean => {
  const clean = String(path || '').split('?')[0]
  return clean === ADMIN_LOGIN_PATH || clean === MOBILE_ADMIN_LOGIN_PATH
}

export const isSafeInternalRedirect = (target: string): boolean => {
  // 仅允许站内路径：以单 / 开头、不以 // 或 /auth/login 自身开头（防开放重定向与循环）
  if (!target || !target.startsWith('/')) return false
  if (target.startsWith('//')) return false
  if (isLoginPath(target.split('?')[0])) return false
  return true
}

/** 管理端登录页：移动控制台走 /admin/m/login，其余走 /admin/login。 */
export const resolveAdminLoginPath = (target: string): string => {
  return target.startsWith('/admin/m/') ? MOBILE_ADMIN_LOGIN_PATH : ADMIN_LOGIN_PATH
}

/**
 * 构造登录页跳转目标（供手动 push 时使用）。
 */
export const buildLoginLocation = (redirectPath = ''): { path: string; query: Record<string, string> } => {
  const query: Record<string, string> = {}
  if (redirectPath && isSafeInternalRedirect(redirectPath)) {
    query.redirect = redirectPath
  }
  return { path: LOGIN_PATH, query }
}

/**
 * 解析登录成功后的回跳地址；不合法则回落到默认路径。
 */
export const resolveLoginRedirect = (redirectPath: string | null | undefined, fallback = '/home'): string => {
  if (redirectPath && isSafeInternalRedirect(redirectPath)) {
    return redirectPath
  }
  return fallback
}
