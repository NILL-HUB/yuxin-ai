import router from '@/router'
import { isAdminPath } from '@/shared/utils/realm'
import auth from '@/shared/utils/auth'
import {
  ADMIN_LOGIN_PATH,
  LOGIN_PATH,
  buildLoginLocation,
  isAdminLoginPath,
  isLoginPath,
  isSafeInternalRedirect,
  resolveAdminLoginPath,
  resolveLoginRedirect,
} from '@/shared/utils/login-path'

/**
 * 统一跳转登录页并携带回跳地址。
 * 已在登录页时不动作；已登录时不动作。
 *
 * 按 realm 分流：管理端 401 必须回管理端登录页（`/admin/login`），
 * 不能把仍在管理端的请求踢到用户端 `/auth/login`（2026-11-13 实测：
 * localStorage 残留失效 admin token 时，`/admin/auth/me` 401 后跳到
 * 用户端登录页，管理端登录表单不可达）。
 *
 * @param redirectPath 触发 401 的原始路径（来自 AUTH_REQUIRED_EVENT detail）；
 *                     缺省时取当前路由。
 * @param realm        触发 401 的请求所属端；admin 请求即便当前路由尚未切换
 *                     到 /admin（首屏守卫阶段 currentRoute 仍是 '/'）也必须回
 *                     管理端登录页。
 */
export const redirectToLogin = (
  redirectPath?: string,
  realm?: 'admin' | 'user',
): void => {
  const current = router.currentRoute.value
  const target = isSafeInternalRedirect(String(redirectPath || ''))
    ? String(redirectPath)
    : current.fullPath

  if (realm === 'admin' || isAdminPath(target)) {
    if (isAdminLoginPath(current.fullPath) || isAdminLoginPath(target)) return
    const adminTarget = isAdminPath(target)
      ? target
      : isAdminPath(current.fullPath)
        ? current.fullPath
        : ''
    const query: Record<string, string> = { reason: 'expired' }
    if (adminTarget && adminTarget !== '/admin') {
      query.redirect = adminTarget
    }
    void router.push({ path: resolveAdminLoginPath(adminTarget), query })
    return
  }

  if (auth.isLogin()) return
  if (isLoginPath(current.fullPath.split('?')[0])) return
  const query: Record<string, string> = {}
  if (current.fullPath && current.fullPath !== '/') {
    query.redirect = current.fullPath
  }
  void router.push({ path: LOGIN_PATH, query })
}

export {
  ADMIN_LOGIN_PATH,
  LOGIN_PATH,
  buildLoginLocation,
  isAdminLoginPath,
  isSafeInternalRedirect,
  resolveLoginRedirect,
}
