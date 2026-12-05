/**
 * 会话页返回按钮必须回到「真实来路」，不能在会话↔会话列表间打转。
 *
 * ## Bug（2026-12-06 用户实测）
 *
 * `MobileChat.vue` 的 `goBack` 硬编码：
 *
 * ```js
 * const goBack = () => {
 *   void router.push({ path: '/m/chat' })   // ← 永远去会话列表
 * }
 * ```
 *
 * 用户从 `/m/home`（或 `/m/approvals`、`/m/mine`）点进会话后：
 * 返回 → `/m/chat`（会话列表）→ 点回同一会话 → 返回 → 又回列表…
 * **永远在两者之间打转，回不到原始上层页面。**
 *
 * ## 正确口径
 *
 * 优先 `router.back()`（按真实历史返回）；只有**站内无历史**
 * （直接深链打开 / 新标签页首条）时才回落到固定目标。
 *
 * 判断用 `history.state.back`（vue-router 维护的**站内**上一条路由）
 * 而不是 `history.length` —— 后者是浏览器全局历史长度，从地址栏
 * 直接打开页面时也可能是 2+，会误判「有站内历史」。
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

const CHAT_SOURCE = readFileSync(
  resolve(__dirname, '../MobileChat.vue'),
  'utf-8',
)

describe('会话页返回按钮', () => {
  it('goBack 不再硬编码 push 到 /m/chat', () => {
    // 提取 goBack 函数体
    const idx = CHAT_SOURCE.indexOf('const goBack = () =>')
    expect(idx, '未找到 goBack 定义').toBeGreaterThan(0)
    const body = CHAT_SOURCE.slice(idx, idx + 400)

    expect(
      body,
      'goBack 仍在硬编码 `router.push({ path: \'/m/chat\' })` —— '
        + '会让用户在会话与会话列表之间无限打转，回不到原始上层页面',
    ).not.toMatch(/router\.push\(\s*\{\s*path:\s*'\/m\/chat'/)
  })

  it('goBack 优先走 router.back()', () => {
    const idx = CHAT_SOURCE.indexOf('const goBack = () =>')
    const body = CHAT_SOURCE.slice(idx, idx + 400)
    expect(body, 'goBack 没有使用 router.back() —— 无法按真实历史返回').toContain(
      'router.back()',
    )
  })

  it('用 history.state.back 判断站内历史，而不是 history.length', () => {
    const idx = CHAT_SOURCE.indexOf('const goBack = () =>')
    const body = CHAT_SOURCE.slice(idx, idx + 400)
    expect(
      body,
      'goBack 用 history.length 判断 —— 它含站外记录（地址栏直接打开时也 ≥2），会误判',
    ).not.toContain('history.length')
    expect(body, 'goBack 未使用 history.state.back').toContain('state')
  })

  it('无站内历史时回落到 /m/home（不是会话列表）', () => {
    const idx = CHAT_SOURCE.indexOf('const goBack = () =>')
    const body = CHAT_SOURCE.slice(idx, idx + 400)
    // 深链直达会话时，返回应回极简首屏，而不是列表
    expect(body, '深链兜底目标不是 /m/home').toContain("'/m/home'")
  })
})

/**
 * ## 为什么这里**不做** memory-history 行为测试
 *
 * 我试过：用 `createMemoryHistory` + 真实 router 跑「首屏 → 会话 → 返回」，
 * 期望验到 `router.back()` 分支。结果发现：
 *
 * ```
 * after /a: {"scroll":null}
 * after /b: {}          ← 没有 back 字段
 * ```
 *
 * `createMemoryHistory` **不维护 `state.back`**（那是 `useHistoryStateNavigation`
 * 的职责，只在真实 `window.history` 下工作，见 vue-router 源码
 * `dist/vue-router.js:106` 的 `back: null` 初始化与每次 `changeLocation` 写入）。
 *
 * 后果：memory 环境下 `goBack` 永远走「无站内历史 → replace('/m/home')」分支，
 * 「从 /m/mine 进会话 → 返回回 /m/mine」这类用例必然失败。
 * 但那是**测试环境限制**，不是实现 bug —— 生产用 `createWebHistory` /
 * `createWebHashHistory`，`state.back` 正常维护。
 *
 * 强行保留那类用例只有两个结局：把断言改成 `/m/home`（那就等于没验 back），
 * 或给测试打补丁模拟 state（那验的是补丁不是实现）。
 *
 * ## 这条 bug 靠什么保证不回归
 *
 * 1. **静态守卫**（本文件前 4 条）：goBack 不得硬编码 `push('/m/chat')`、
 *    必须调 `router.back()`、必须读 `state.back` 而非 `history.length`、
 *    兜底目标必须是 `/m/home`。
 * 2. **真实环境验证**：手机浏览器打开 `/m/home` → 进会话 → 点返回，
 *    必须回到 `/m/home`（而不是 `/m/chat`）。
 */
