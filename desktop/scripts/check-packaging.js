// 打包清单校验：防止「main.js 新增了本地 require，但 build.files 漏登记」
// 导致装完后 Electron 启动即弹 “Error launching app”（app.asar 里缺文件）。
//
// 历史事故（2026-10-07 实测）：main.js 引入 `require('./device-gateway')`
// 但 device-gateway.js 未加入 build.files —— 安装版双击只显示 Error 对话框，
// 主进程逻辑（worker/配置拉取）全部未执行；源码模式却完全正常（文件都在磁盘）。
//
// 历史事故（2026-10-21 实测）：tray.js 引用 tray-icon.png，但文件从未入库、
// build.files 也未登记，安装版托盘拿到空图 → 右下角只有一个看不见的占位。
//
// 同时守住 win 段：`signAndEditExecutable: false` 会跳过 rcedit，exe 的
// FileDescription/ProductName 保持 Electron 出厂值 —— 任务管理器里主进程与
// 一树 Chromium 子进程全显示 “Electron”。图标与进程命名都依赖这一步。
const fs = require('node:fs')
const path = require('node:path')

const root = path.join(__dirname, '..')
const pkg = require(path.join(root, 'package.json'))
const mainSrc = fs.readFileSync(path.join(root, 'main.js'), 'utf-8')
const errors = []

// 发版说明会被 electron-builder 原样写进 latest.yml 的 releaseNotes，客户端
// 「发现新版本」弹窗直接展示。文件头部的维护说明曾整段泄露给用户
// （2026-12-11 0.1.56 实测：electron-builder 用法 + 每次发版前更新提示），
// 这里在发布前拦住内部标记，避免同类内容再次进入安装包。
const releaseNotesRelative =
  pkg.build && pkg.build.releaseInfo && pkg.build.releaseInfo.releaseNotesFile
if (releaseNotesRelative) {
  const releaseNotesPath = path.join(root, releaseNotesRelative)
  if (!fs.existsSync(releaseNotesPath)) {
    errors.push(`发版说明文件不存在：${releaseNotesRelative}`)
  } else {
    const notes = fs.readFileSync(releaseNotesPath, 'utf-8')
    // 只检查**第一个版本小节之前**的头部：那里是维护者说明（曾整段泄露给用户）。
    // 版本正文是用户可见文案，允许合理提及这些词（如「修复：更新弹窗里出现了
    // 内部说明」这类版本说明本身）——全文匹配会把正当文案误判为违规。
    const firstHeading = notes.search(/^#{2,3}\s*\d+\.\d+\.\d+/m)
    const header = firstHeading === -1 ? notes : notes.slice(0, firstHeading)
    for (const marker of [
      'electron-builder',
      'releaseNotesFile',
      'npm run dist',
      '每次发版前更新',
    ]) {
      if (header.includes(marker)) {
        errors.push(`发版说明头部含内部维护说明（${marker}），会原样展示给用户`)
      }
    }
    if (!/^#{2,3}\s*\d+\.\d+\.\d+/m.test(notes)) {
      errors.push('发版说明缺少版本小节（如 ## 0.1.56）')
    }
    const latestVersion = notes.match(/^#{2,3}\s*(\d+\.\d+\.\d+)/m)
    if (latestVersion && latestVersion[1] !== pkg.version) {
      errors.push(
        `发版说明首个版本 ${latestVersion[1]} 与 package.json 的 ${pkg.version} 不一致`
      )
    }
  }
}

// 仅统计形如 require('./xxx') 的本地模块（含连字符命名），排除 require('./x/y') 子目录写法。
const requiredFiles = [
  ...new Set(
    [...mainSrc.matchAll(/require\('\.\/([a-zA-Z0-9_-]+)'\)/g)].map((m) => `${m[1]}.js`)
  ),
]
const declared = new Set(pkg.build && pkg.build.files ? pkg.build.files : [])
for (const file of requiredFiles) {
  if (!declared.has(file)) errors.push(`main.js 依赖 ${file}，但 build.files 未登记`)
}

// 运行时按路径加载的文件（loadFile / preload）不会被 `require('./x')` 扫到：
// 典型是覆盖层页面与它的专用 preload。历史同源事故：require 扫到了、路径引用的漏了，
// 装机后才暴露。这里显式收集 path.join(__dirname, '<file>') 的字面量。
const pathJoinedFiles = [
  ...new Set(
    [...mainSrc.matchAll(/path\.join\(__dirname,\s*'([^']+)'\)/g)]
      .map((m) => m[1])
      .filter((name) => /\.(html|js|json|png|svg)$/i.test(name))
  ),
]
for (const file of pathJoinedFiles) {
  if (!fs.existsSync(path.join(root, file))) {
    errors.push(`main.js 通过路径加载 ${file}，但文件不存在`)
    continue
  }
  if (!declared.has(file) && !declared.has('assets/**')) {
    errors.push(`main.js 通过路径加载 ${file}，但 build.files 未登记（安装版 app.asar 里不存在）`)
  }
}

// 图标资源：运行时（托盘/窗口）与安装包（exe 图标）都要有真实文件
const { TRAY_ICON_RELATIVE_PATH, APP_ICON_RELATIVE_PATH } = require(path.join(root, 'tray-icon.js'))
const assetsGlobDeclared = declared.has('assets/**') || declared.has('assets')
for (const relative of [TRAY_ICON_RELATIVE_PATH, APP_ICON_RELATIVE_PATH]) {
  const normalized = relative.split(path.sep).join('/')
  if (!fs.existsSync(path.join(root, relative))) {
    errors.push(`图标资源缺失：${normalized}（不会被 Electron 读到，托盘会显示为空）`)
  }
  if (!assetsGlobDeclared && !declared.has(normalized)) {
    errors.push(`图标资源 ${normalized} 未登记进 build.files（安装版 app.asar 里不存在）`)
  }
}
const winIcon = pkg.build && pkg.build.win && pkg.build.win.icon
if (!winIcon) {
  errors.push('build.win.icon 未配置：exe/安装包会沿用 Electron 默认图标')
} else if (!fs.existsSync(path.join(root, winIcon))) {
  errors.push(`build.win.icon 指向的文件不存在：${winIcon}`)
}
if (pkg.build && pkg.build.win && pkg.build.win.signAndEditExecutable === false) {
  errors.push(
    'build.win.signAndEditExecutable=false 会跳过图标与版本信息写入，' +
      '任务管理器里 Electron 子进程仍显示 "Electron"；只需跳过签名请用 signExecutable=false'
  )
}

// 管理端页面代码不得进入桌面安装包：桌面端面向普通用户，/admin 的页面、表单与
// 编辑器属于管理面。构建侧由 ui/vite.config.ts 的 desktop-exclude-admin 裁剪。
//
// 边界：router 守卫仍需要 admin 认证工具（admin-auth）与共享商店页的只读接口
// （admin-mcp 等），它们是不到 1 KB 的 API 封装，不属于页面代码；因此对小体积
// chunk 放行，只拦截真正的页面/编辑器 chunk（历史上单个页面 chunk 均 > 5 KB）。
const ADMIN_CHUNK_SOFT_LIMIT = 2048
const uiDistAssets = path.join(root, '..', 'ui', 'dist-desktop', 'assets')
if (fs.existsSync(uiDistAssets)) {
  const adminChunks = fs
    .readdirSync(uiDistAssets)
    .filter((file) => /admin/i.test(file) && file.endsWith('.js'))
    .map((file) => ({ file, size: fs.statSync(path.join(uiDistAssets, file)).size }))
    .filter((c) => c.size >= ADMIN_CHUNK_SOFT_LIMIT)
  if (adminChunks.length > 0) {
    errors.push(
      `桌面产物包含 ${adminChunks.length} 个管理端页面 chunk（如 ${adminChunks[0].file}, ` +
        `${adminChunks[0].size} B）：desktop-exclude-admin alias 失效或 router 又用了静态 import`
    )
  } else {
    const small = fs
      .readdirSync(uiDistAssets)
      .filter((file) => /admin/i.test(file) && file.endsWith('.js')).length
    console.log(`[packaging] 管理端页面 chunk 0 个（保留 ${small} 个 < 2 KB 的认证/API 封装）`)
  }
} else {
  // 首次打包时 dist-desktop 可能尚未生成（build:ui 在 check 之后运行），跳过不报错
  console.log('[packaging] 未找到 ui/dist-desktop/assets，跳过管理端 chunk 检查')
}

if (errors.length > 0) {
  console.error(
    `[packaging] 打包清单校验失败：\n  - ${errors.join('\n  - ')}\n` +
      '请修正 package.json / 资源文件，否则安装版会出现启动失败、空托盘或错误的进程名。'
  )
  process.exit(1)
}

console.log(
  `[packaging] 打包清单校验通过：${requiredFiles.length} 个本地依赖 + 图标资源均已登记。`
)
