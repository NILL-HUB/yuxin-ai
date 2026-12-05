/**
 * 移动壳入口落点必须是 `/m/home`（极简首屏），不是 `/m/chat`（会话列表）。
 *
 * ## 为什么锁这条
 *
 * PRD `docs/prd/modules/11-mobile-client.md` §1.2 明确写「极简首屏（`/m/home`，默认入口）」，
 * 并用了整节描述首屏能力：按住说话 / 打字、「这次在哪做」环境选择、
 * `POST /assistant-agent/home-route` 的指代路由（精度阈值 0.85、2 槽有界执行器）——
 * 这些**只在用户真正落到 `/m/home` 时生效**。
 *
 * 2026-12-06 实测发现全局守卫把站外根路径（`/` 或 `/home`）在移动壳下送到
 * `/m/chat`，导致新用户第一次打开网址直接看到会话列表，首屏能力在首次入口上
 * 完全用不到。用户确认改回 `/m/home`。
 *
 * 本测试用静态断言锁定落点，防止再次漂移（历史 `993c85da` 就是漂移进来的）。
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const ROUTER_SOURCE = readFileSync(
  resolve(__dirname, '../index.ts'),
  'utf-8',
)

describe('移动壳入口落点', () => {
  it('根路径/默认首页在移动壳下跳 /m/home 而不是 /m/chat', () => {
    // ⚠️ `shouldUseMobileShell()` 在文件里出现 3 处：管理端 2 处（/admin/m 登录分流）
    // + 用户端 1 处（根路径进移动壳）。必须精确定位**用户端**那处——
    // 用 `to.path === '/' || to.path === '/home'` 作为锚点。
    const anchor = String.raw`(to.path === '/' || to.path === '/home') && shouldUseMobileShell()`
    const idx = ROUTER_SOURCE.indexOf(anchor)
    expect(idx, '未找到用户端移动壳守卫（锚点变了？）').toBeGreaterThan(0)

    const window = ROUTER_SOURCE.slice(idx, idx + 400)
    expect(window, '移动壳守卫的落点不是 /m/home').toContain("path: '/m/home'")
    expect(window, '移动壳守卫仍在跳 /m/chat（会话列表）').not.toContain("path: '/m/chat'")
  })

  it('管理端 /admin/m 分流不受影响（仍是 /admin/m）', () => {
    // 反向：确认我们只改了用户端落点，管理端 2 处保持原样
    expect(ROUTER_SOURCE).toContain("shouldUseMobileShell() ? '/admin/m' : '/admin'")
    expect(ROUTER_SOURCE).toContain("shouldUseMobileShell() ? { path: '/admin/m/login' } : null")
  })

  it('/m 父路由仍重定向 /m/home', () => {
    expect(ROUTER_SOURCE).toContain("redirect: '/m/home'")
  })

  it('移动端路由名 mobile-home / mobile-chat 都存在', () => {
    expect(ROUTER_SOURCE).toContain("name: 'mobile-home'")
    expect(ROUTER_SOURCE).toContain("name: 'mobile-chat'")
  })
})
