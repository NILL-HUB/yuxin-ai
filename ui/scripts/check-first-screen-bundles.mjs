/**
 * 首屏分包守门（2026-11-27）
 *
 * 背景（实测事故）：
 * - `manualChunks` 把 monaco 命名成 chunk → Rollup 当作共享块，vue 符号被提升进去，
 *   首屏 theme/router chunk 静态 import 它，首页被迫下载 1.05MB(gzip) 编辑器；
 * - 兜底 `vendor` 把「只被文件预览懒加载用」的 @vue-office(docx/xlsx/pdf/pptx)
 *   收进来，而 vendor 同时含首屏必需库 → 整个 vendor 首屏加载，总资源 3.7MB。
 *
 * 这个脚本用构建产物的**真实模块清单**（vite.config 的 emit-chunk-modules +
 * Rollup manifest）检查：
 * 1. 首屏静态闭包（entry + 静态 imports）不得包含任何重库；
 * 2. 首屏 JS gzip 总量不超过阈值；
 * 3. 非首屏动态入口（页面）的静态闭包不得把「只该按需加载」的重库拖进来
 *    （monaco 仅允许编辑器页面，@vue-office/mermaid/elkjs/pdf/xlsx 一律不允许）。
 *
 * 用法：node scripts/check-first-screen-bundles.mjs [--dist dist|dist-desktop]
 * 已挂到 npm postbuild / postbuild:desktop，构建即守门。
 */
import fs from 'node:fs'
import path from 'node:path'
import zlib from 'node:zlib'

const distArgIndex = process.argv.indexOf('--dist')
const dist = distArgIndex !== -1 ? process.argv[distArgIndex + 1] : 'dist'
const viteDir = path.join(dist, '.vite')
const manifestPath = path.join(viteDir, 'manifest.json')
const modulesPath = path.join(viteDir, 'chunk-modules.json')

const fail = (message) => {
  console.error(`\n[bundles] ❌ ${message}`)
  process.exitCode = 1
}

if (!fs.existsSync(manifestPath) || !fs.existsSync(modulesPath)) {
  fail(`缺少构建清单（${manifestPath} / ${modulesPath}），请先执行 vite build`)
  process.exit(1)
}

const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'))
const chunkModules = JSON.parse(fs.readFileSync(modulesPath, 'utf8'))

/** 重库规则：package 路径片段 → 展示名 + 页面级严重级别 + 允许的页面（仅 monaco）。 */
const HEAVY_RULES = [
  {
    key: 'monaco',
    fragments: ['node_modules/monaco-editor/'],
    level: 'page-fail-unless-allowed',
  },
  { key: '@vue-office', fragments: ['node_modules/@vue-office/'], level: 'page-fail' },
  { key: 'pdfjs-dist', fragments: ['node_modules/pdfjs-dist/'], level: 'page-fail' },
  { key: 'xlsx', fragments: ['node_modules/xlsx/'], level: 'page-fail' },
  { key: 'docx-preview', fragments: ['node_modules/docx-preview/'], level: 'page-fail' },
  { key: 'mermaid', fragments: ['node_modules/mermaid/'], level: 'page-fail' },
  { key: 'elkjs', fragments: ['node_modules/elkjs/'], level: 'page-fail' },
  { key: 'cytoscape', fragments: ['node_modules/cytoscape/'], level: 'page-warn' },
  { key: 'echarts', fragments: ['node_modules/echarts/'], level: 'page-warn' },
]

/** monaco 只在「编辑器就是页面内容」的入口允许页面级静态加载。 */
const MONACO_ALLOWED_PAGES = [
  // 应用编辑器（表单/工作流/Python 代码节点）
  'src/admin/views/apps/AdminAppDetailView.vue',
  'src/admin/views/apps/AdminAppPublishedView.vue',
  'src/admin/views/AdminWorkflowDetailView.vue',
  'src/admin/views/workflows/AdminWorkflowDetailView.vue',
  'src/shared/components/FullscreenCodeEditor.vue',
  'src/shared/workflow-editor/components/infos/CodeNodeInfo.vue',
  // 右侧工作台的文件编辑器（打开工作台才挂载）
  'src/shared/components/workbench/panels/FileWorkbenchPanel.vue',
]

/** chunk.modules 同时包含 CSS（如 @vue-office/docx/lib/index.css）：样式不计入重库判定。 */
const isStyleModule = (id) => /\.(css|scss|sass|less|styl)(\?|$)/i.test(id)

const heavyOfModules = (modules) => {
  const jsModules = modules.filter((id) => !isStyleModule(id))
  const hits = new Set()
  for (const rule of HEAVY_RULES) {
    if (jsModules.some((id) => rule.fragments.some((fragment) => id.includes(fragment)))) {
      hits.add(rule.key)
    }
  }
  return [...hits]
}

const chunkGzipSize = (() => {
  const cache = new Map()
  return (fileName) => {
    if (!fileName) return 0
    if (cache.has(fileName)) return cache.get(fileName)
    const file = path.join(dist, fileName)
    let size = 0
    try {
      size = zlib.gzipSync(fs.readFileSync(file)).length
    } catch {
      size = 0
    }
    cache.set(fileName, size)
    return size
  }
})()

const collectStaticClosure = (rootKeys) => {
  const seen = new Set()
  const stack = [...rootKeys].filter(Boolean)
  while (stack.length) {
    const key = stack.pop()
    if (seen.has(key)) continue
    const item = manifest[key]
    if (!item) continue
    seen.add(key)
    for (const dep of item.imports || []) stack.push(dep)
  }
  return seen
}

const modulesOfClosure = (keys) => {
  const modules = []
  for (const key of keys) {
    const item = manifest[key]
    const file = item?.file
    if (file && chunkModules[file]) modules.push(...chunkModules[file])
  }
  return modules
}

// 以 index.html 为根；manifest 缺失入口时无法守门，直接失败
if (!manifest['index.html']) {
  fail('manifest 缺少 index.html 入口')
  process.exit(1)
}
const firstScreen = collectStaticClosure(['index.html'])
// modulepreload 的 chunk 在 manifest 中体现为 entry 的 imports；若缺失则从 index.html 兜底
const firstScreenFiles = new Set(
  [...firstScreen].map((key) => manifest[key]?.file).filter(Boolean),
)
const firstScreenModules = modulesOfClosure(firstScreen)
const firstScreenHeavy = heavyOfModules(firstScreenModules)
const firstScreenSizeKb = Math.round(
  [...firstScreenFiles].reduce((sum, file) => sum + chunkGzipSize(file), 0) / 1024,
)
const FIRST_SCREEN_LIMIT_KB = 1200

console.log(
  `[bundles] 首屏静态闭包：${firstScreenFiles.size} chunks / ${firstScreenSizeKb}KB(gzip)`,
)
console.log(
  `[bundles] 首屏包体最大：${[...firstScreenFiles]
    .sort((a, b) => chunkGzipSize(b) - chunkGzipSize(a))
    .slice(0, 5)
    .map((file) => `${path.basename(file)}=${Math.round(chunkGzipSize(file) / 1024)}KB`)
    .join(', ')}`,
)

if (firstScreenHeavy.length) {
  fail(`首屏静态加载了重库：${firstScreenHeavy.join(', ')}（应改为按需/动态加载）`)
} else {
  console.log('[bundles] 首屏无重库 ✅')
}

if (firstScreenSizeKb > FIRST_SCREEN_LIMIT_KB) {
  fail(`首屏 JS 体积 ${firstScreenSizeKb}KB(gzip) 超过阈值 ${FIRST_SCREEN_LIMIT_KB}KB`)
} else {
  console.log(`[bundles] 首屏体积 ${firstScreenSizeKb}KB ≤ 阈值 ${FIRST_SCREEN_LIMIT_KB}KB ✅`)
}

// ---- 页面级：动态入口（懒加载页面/组件）的静态闭包不得含「只该按需」的重库 ----
const pageIssues = []
const pageWarnings = []
for (const [key, item] of Object.entries(manifest)) {
  if (!item.isDynamicEntry || !item.src || !item.src.startsWith('src/')) continue
  const closure = collectStaticClosure([key])
  const incremental = [...closure].filter((depKey) => !firstScreen.has(depKey))
  const heavy = heavyOfModules(modulesOfClosure(incremental))
  if (!heavy.length) continue
  for (const hit of heavy) {
    const rule = HEAVY_RULES.find((entryRule) => entryRule.key === hit)
    if (!rule) continue
    const allowedPage =
      rule.level === 'page-fail-unless-allowed' && MONACO_ALLOWED_PAGES.includes(item.src)
    if (rule.level === 'page-warn' || allowedPage) {
      pageWarnings.push(`${item.src} → ${hit}`)
    } else {
      pageIssues.push(`${item.src} → ${hit}`)
    }
  }
}

if (pageWarnings.length) {
  console.log(`[bundles] 页面级提示（图表/图谱页面按需加载，属预期）：`)
  for (const warning of [...new Set(pageWarnings)].slice(0, 20)) console.log(`  · ${warning}`)
}

if (pageIssues.length) {
  fail(
    `以下页面打开时会静态加载「只应按需」的重库：\n  ` +
      [...new Set(pageIssues)].join('\n  '),
  )
} else {
  console.log('[bundles] 所有懒加载页面均未静态拖入文档预览/图表/编辑器重库 ✅')
}

if (process.exitCode) {
  console.error('\n[bundles] 判定：失败（见上）。修复方向：')
  console.error('  1) 命名 manualChunks 会被 Rollup 当共享块提升依赖 → 对懒加载大库 return undefined；')
  console.error('  2) 大库/预览组件在页面内用 defineAsyncComponent 或 await import 延后加载；')
  console.error('  3) 首屏确实需要的库才留在 vendor，其余从 vendor 分出。')
} else {
  console.log('[bundles] 判定：通过 ✅')
}
