/**
 * 桌面构建的管理端占位模块。
 *
 * `ui/vite.config.ts` 在 `--mode desktop` 下用 alias 把 `@/admin/**` 全部指向这里，
 * 使整棵管理端子树不可达、不产出 chunk（桌面安装包面向普通用户）。
 * 默认导出空对象：router 里 `component: () => import(...)` 拿到的组件为空，
 * 但桌面端路由守卫会在到达前把 /admin 重定向到首页。
 */
export default {}

/**
 * 移动端管理页（`src/mobile/admin/*`）会引用 `@/admin/utils/admin-agent-display`
 * 的展示工具。桌面构建把这些页面一并打包，但管理端路由在桌面端不可达，
 * 因此这里提供最小安全实现，保证模块可解析、不会产出真实管理端逻辑。
 */
export const formatAgentTime = (_value?: number | null, placeholder = '-') => placeholder

export const getAgentAvatarStyle = (_seed?: string) => ({})

export const getAgentAvatarText = (_name?: string) => ''
