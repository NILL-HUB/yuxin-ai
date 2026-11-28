/**
 * 路由名守卫（2026-11-27）
 *
 * 事故：管理端应用详情页的 `PresetPromptTextarea` 把「提示词对比」指向了不存在的
 * `space-apps-prompt-compare`。`<router-link :to="{ name: ... }">` 在渲染期解析失败会
 * 抛 "No match for ..."，直接中断整棵组件树——内容区白屏（左侧菜单还在）。
 *
 * 本测试静态扫描：源码中所有 kebab-case 的 `name: 'xxx'` 必须能在 router 中定义。
 * 跨 realm（如 admin 组件引用用户端 space-* 路由）不会白屏但会跳到错误端，
 * 这里额外约束管理端组件不得引用 space-*。
 */
import fs from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

const SRC = path.resolve(process.cwd(), 'src')
const ROUTER_FILE = path.join(SRC, 'router', 'index.ts')

/** 值形如路由名、但实际不是路由的已知项（技能 source_key 示例）。 */
const NON_ROUTE_NAMES = new Set(['my-skill-v1'])

const walk = (dir: string, out: string[] = []): string[] => {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      if (['node_modules', 'tmp', 'dist', 'dist-desktop'].includes(entry.name)) continue
      walk(full, out)
    } else if (/\.(vue|ts)$/.test(entry.name)) {
      out.push(full)
    }
  }
  return out
}

const routeNames = new Set(
  [...fs.readFileSync(ROUTER_FILE, 'utf-8').matchAll(/\bname:\s*['"]([^'"]+)['"]/g)].map(
    (match) => match[1],
  ),
)

const uses: Array<{ name: string; file: string }> = []
for (const file of walk(SRC)) {
  if (file === ROUTER_FILE) continue
  const rel = path.relative(SRC, file).split(path.sep).join('/')
  if (rel.includes('__tests__/')) continue
  const source = fs.readFileSync(file, 'utf-8')
  for (const match of source.matchAll(/\bname:\s*['"]([a-z0-9]+(?:-[a-z0-9]+)+)['"]/g)) {
    const name = match[1]
    if (NON_ROUTE_NAMES.has(name)) continue
    uses.push({ name, file: rel })
  }
}

describe('路由名守卫', () => {
  it('所有 name: 引用的路由都必须已在 router 中定义', () => {
    const missing = uses.filter((item) => !routeNames.has(item.name))
    const detail = missing.map((item) => `  ${item.name}  (${item.file})`).join('\n')
    expect(missing, `发现未定义的路由名（渲染期会白屏）：\n${detail}`).toEqual([])
  })

  it('管理端组件不得引用用户端 space-* 路由', () => {
    const forbidden = uses.filter(
      (item) => item.file.startsWith('admin/') && item.name.startsWith('space-'),
    )
    const detail = forbidden.map((item) => `  ${item.name}  (${item.file})`).join('\n')
    expect(forbidden, `管理端组件引用了用户端路由（会跳到错误端）：\n${detail}`).toEqual([])
  })
})
