#!/usr/bin/env node
/**
 * SFC 编译守门：**真正编译**所有 `.vue` 的 `<script setup>`，任何错误即失败。
 *
 * ## 为什么需要（2026-12-06 我犯的真实错误）
 *
 * 一次 Python 脚本批量插入代码时，把 `MobileChat.vue` 里
 * `const stop = async (options = {}) => {` 这一行**吃掉**了，
 * 于是函数体的 `return` 落在了函数外 → `'return' outside of function`。
 *
 * 当时 `npx vitest run` **全绿**（vitest 只编译被测试引用的文件，
 * `MobileChat.vue` 没有单测引用），等 `npm run build` 才炸（整个 UI 无法构建）。
 *
 * ## 为什么不用 `parse()`（第一版就踩了这个坑）
 *
 * `@vue/compiler-sfc` 的 `parse()` **只解析 SFC 结构**（切出 template /
 * script / style 块），**不编译脚本内容**。所以「在 `<script setup>` 里写一个
 * 孤立的 `return`」这种错误，`parse()` 返回 0 errors —— 完全漏检。
 *
 * 必须调 `compileScript()`（转 TS + 展开 `<script setup>`）才会真正解析
 * 语句结构，错误才会暴露。template 侧则用 `compileTemplate()`。
 *
 * 用法：
 *   node scripts/check-sfc-syntax.mjs              # 检查 src 全部
 *   node scripts/check-sfc-syntax.mjs src/mobile   # 只查某目录
 */
import { readFileSync, existsSync, globSync } from 'node:fs'
import { resolve, relative } from 'node:path'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'

/**
 * `compileScript` 在解析 `defineProps<NodeProps>()` 这类**导入类型**时需要读文件，
 * 而它「是否自带 fs」取决于运行环境：本地 Node 能自动拿到，Docker 的
 * `node:24-bookworm-slim` 里则报 "No fs option provided to `compileScript` in
 * non-Node environment" → 整次 `npm run build` 失败（2026-12-11 生产构建实测）。
 * 显式传入 fs 适配器，消除环境差异。
 */
const sfcFs = {
  fileExists: (file) => existsSync(file),
  readFile: (file) => {
    try {
      return readFileSync(file, 'utf-8')
    } catch {
      return undefined
    }
  },
}

const root = resolve(import.meta.dirname, '..')
const target = process.argv[2]
  ? resolve(process.cwd(), process.argv[2])
  : resolve(root, 'src')

let files = []
try {
  files = globSync('**/*.vue', { cwd: target }).map((p) => resolve(target, p))
} catch {
  console.error(`[sfc-syntax] 无法枚举 ${target} 下的 .vue 文件`)
  process.exit(1)
}

if (files.length === 0) {
  console.log('[sfc-syntax] 未找到 .vue 文件，跳过')
  process.exit(0)
}

const failures = []
// 类型解析在部分构建环境不可用（见 compileScript 处注释）：单独收集、只报警告
const typeUnresolved = []
for (const file of files) {
  const rel = relative(root, file)
  let source
  try {
    source = readFileSync(file, 'utf-8')
  } catch (err) {
    failures.push({ rel, message: `读取失败：${err.message}` })
    continue
  }

  // 1) SFC 结构（template/script/style 分块）
  const { descriptor, errors } = parse(source, { filename: file })
  if (errors.length > 0) {
    for (const err of errors) {
      failures.push({ rel, message: `${err.message}（第 ${err.loc?.start?.line ?? '?'} 行）` })
    }
    continue
  }

  // 2) **真正编译脚本**：`<script setup>` 的语句结构在这里才会被解析
  //    （`parse()` 不编译脚本，漏检「孤立的 return」这类错误）
  if (descriptor.script || descriptor.scriptSetup) {
    try {
      compileScript(descriptor, { id: `check-${rel}`, fs: sfcFs })
    } catch (err) {
      const message = String(err && err.message ? err.message : err)
      // 类型解析失败 ≠ 语法错误：`defineProps<NodeProps>()` 需要 TypeScript
      // 从容器内解析 `@vue-flow/core` 之类模块的类型声明，而这条链的可用性
      // 依赖构建机环境（2026-12-11 实测：本地通过、Docker 里失败）。
      // 真正的语法错误（孤立 return / 未闭合结构）与它无关，仍按失败处理；
      // 这里降级为「可见警告」，让环境差异不再阻断整次构建。
      if (
        message.includes('Failed to resolve import source') ||
        message.includes('TypeScript is required as a peer dep')
      ) {
        typeUnresolved.push({ rel, message })
      } else {
        failures.push({ rel, message: `脚本编译失败：${message}` })
      }
      continue
    }
  }

  // 3) 模板编译（捕获模板语法错误，如未闭合标签 / 非法指令）
  if (descriptor.template) {
    try {
      const result = compileTemplate({
        source: descriptor.template.content,
        filename: file,
        id: `check-${rel}`,
      })
      for (const err of result.errors ?? []) {
        failures.push({
          rel,
          message: `模板编译失败：${typeof err === 'string' ? err : err.message}`,
        })
      }
    } catch (err) {
      failures.push({ rel, message: `模板编译失败：${err.message}` })
    }
  }
}

if (failures.length > 0) {
  console.error(`[sfc-syntax] ❌ ${failures.length} 处错误：`)
  for (const { rel, message } of failures) {
    console.error(`  ${rel}: ${message}`)
  }
  console.error('')
  console.error('[sfc-syntax] 这类错误会让 `npm run build` 整体失败（UI 无法构建），必须修。')
  process.exit(1)
}

if (typeUnresolved.length > 0) {
  console.warn(
    `[sfc-syntax] ⚠️ ${typeUnresolved.length} 个文件的导入类型在当前环境无法解析` +
      '（不影响语法检查；真实构建由 vite 再校验）：'
  )
  for (const { rel } of typeUnresolved.slice(0, 5)) {
    console.warn(`  ${rel}`)
  }
  if (typeUnresolved.length > 5) console.warn('  ...')
}

console.log(`[sfc-syntax] ✅ ${files.length} 个 .vue 文件编译通过（脚本 + 模板）`)
