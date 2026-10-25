/**
 * 桌面构建的管理端占位模块。
 *
 * `ui/vite.config.ts` 在 `--mode desktop` 下用 alias 把 `@/admin/**` 全部指向这里，
 * 使整棵管理端子树不可达、不产出 chunk（桌面安装包面向普通用户）。
 * 默认导出空对象：router 里 `component: () => import(...)` 拿到的组件为空，
 * 但桌面端路由守卫会在到达前把 /admin 重定向到首页。
 */
export default {}
