/**
 * admin / space 上下文的唯一判据。
 *
 * 历史上这段判断散落在 hook、router 守卫、main.ts、页面组件里（约 10 处手写），
 * 边界还不一致（有的用 `startsWith('/admin')`，有的用 `startsWith('/admin/')`，
 * 后者匹配不到精确路径 `/admin`）。统一到这里后：
 * - 组件用 `useRealm()`（响应式）；
 * - 非组件（main.ts / router / utils）用 `isAdminPath` / `isAdminRoute`。
 */

/** 路径是否属于管理端：`/admin` 或 `/admin/...`（忽略 query/hash）。 */
export const isAdminPath = (path: string): boolean => {
  const clean = String(path || '').split('?')[0].split('#')[0]
  return clean === '/admin' || clean.startsWith('/admin/')
}

/** 当前路由是否属于管理端上下文：路径命中，或路由 meta 声明了 realm=admin。 */
export const isAdminRoute = (
  path: string,
  meta?: Record<string, unknown> | null,
): boolean => isAdminPath(path) || meta?.realm === 'admin'
