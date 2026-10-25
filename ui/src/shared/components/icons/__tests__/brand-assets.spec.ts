import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

// 品牌资产守卫（2026-10-21 换标）：防止旧 OpenAgent 环形位图 / 网页 favicon 回潮。
// 图形母版在 desktop/assets/brand/，UI 侧使用标准朱文副本，托盘/favicon 用加粗版。
const ROOT = process.cwd()

describe('品牌图标与 favicon', () => {
  it('侧边栏/登录页使用篆印矢量图，不再引用旧环形位图', () => {
    const icon = readFileSync(join(ROOT, 'src/shared/components/icons/IconYujianwo.vue'), 'utf-8')
    expect(icon).toContain('yujianwo-seal.svg')
    expect(icon).not.toContain('xiaoyu.png')
    expect(existsSync(join(ROOT, 'src/shared/assets/images/yujianwo-seal.svg'))).toBe(true)
  })

  it('网页 favicon 使用 ico 与 apple-touch-icon，旧 webp 已移除', () => {
    const html = readFileSync(join(ROOT, 'index.html'), 'utf-8')
    expect(html).toContain('favicon.ico')
    expect(html).toContain('apple-touch-icon.png')
    expect(html).not.toContain('favicon.webp')
    expect(existsSync(join(ROOT, 'public/favicon.ico'))).toBe(true)
    expect(existsSync(join(ROOT, 'public/apple-touch-icon.png'))).toBe(true)
    expect(existsSync(join(ROOT, 'public/favicon.webp'))).toBe(false)
  })

  it('管理后台不再使用 OA 旧标记', () => {
    const admin = readFileSync(join(ROOT, 'src/admin/layouts/AdminLayout.vue'), 'utf-8')
    expect(admin).not.toContain('>OA<')
    expect(admin).toContain('IconYujianwo')
  })
})
