const { test } = require('node:test')
const assert = require('node:assert')
const fs = require('node:fs')
const path = require('node:path')

// 桌面外壳守卫（2026-10-21 实测缺陷）：
//   1) 没有任何单实例锁 —— 托盘驻留时再次双击会起第二个进程，重探 worker 端口并抢 9876；
//   2) tray.js 引用的 tray-icon.png 从未入库/未登记 build.files —— 托盘是空白占位；
//   3) signAndEditExecutable=false 跳过 rcedit —— exe 的 FileDescription 仍是 Electron，
//      任务管理器里主进程与一树 Chromium 子进程全显示 “Electron”。
// main.js 依赖 electron 无法直接 require，这里对源码与产物做接线断言。

const root = path.join(__dirname, '..')
const mainSrc = fs.readFileSync(path.join(root, 'main.js'), 'utf-8')
const traySrc = fs.readFileSync(path.join(root, 'tray.js'), 'utf-8')
const pkg = require(path.join(root, 'package.json'))
const { TRAY_ICON_RELATIVE_PATH, APP_ICON_RELATIVE_PATH } = require(path.join(root, 'tray-icon.js'))

test('单实例锁：第二个进程退出，并唤起已运行实例的窗口', () => {
  assert.ok(
    mainSrc.includes('app.requestSingleInstanceLock()'),
    'main.js 缺少 requestSingleInstanceLock：多开无法拦截'
  )
  assert.ok(
    mainSrc.indexOf('app.requestSingleInstanceLock()') < mainSrc.indexOf('app.whenReady()'),
    '单实例锁必须在 app ready 之前获取'
  )
  assert.ok(mainSrc.includes("app.on('second-instance'"), '缺少 second-instance 唤醒入口')
  const handlerStart = mainSrc.indexOf("app.on('second-instance'")
  const handler = mainSrc.slice(handlerStart, handlerStart + 400)
  // 2026-11-18：改为按当前形态显示（完整面板 ↔ 组件互斥）。
  // 组件模式下 second-instance 必须弹组件而不是主窗口，否则会出现两个窗口同时可见。
  assert.ok(
    handler.includes('showActiveWindow()'),
    'second-instance 必须调用 showActiveWindow（按当前形态统一显示，避免双窗口）'
  )
  assert.ok(
    mainSrc.includes('if (!hasSingleInstanceLock) return'),
    'whenReady 内部必须再次守卫，避免第二个实例启动 worker / 绑定 9876'
  )
})

test('托盘图标是真实文件、走单一路径模块并登记进 build.files', () => {
  const files = (pkg.build && pkg.build.files) || []
  const assetsDeclared = files.includes('assets/**') || files.includes('assets')
  for (const relative of [TRAY_ICON_RELATIVE_PATH, APP_ICON_RELATIVE_PATH]) {
    const absolute = path.join(root, relative)
    assert.ok(fs.existsSync(absolute), `图标文件不存在：${relative}`)
    const head = fs.readFileSync(absolute).subarray(0, 8)
    assert.deepEqual(
      [...head],
      [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a],
      `${relative} 不是有效 PNG`
    )
    const normalized = relative.split(path.sep).join('/')
    assert.ok(
      assetsDeclared || files.includes(normalized),
      `${normalized} 未登记进 build.files，安装版 app.asar 里读不到`
    )
  }
  assert.ok(traySrc.includes('resolveTrayIconPath'), 'tray.js 必须走 tray-icon.js 的路径解析')
  assert.ok(traySrc.includes('icon.isEmpty()'), 'tray.js 必须检测空图标')
  assert.ok(traySrc.includes('console.error'), '空图标必须显式告警，不能静默显示空白')
})

test('主窗口自绘标题栏且不启用系统 overlay（避免两套窗口按钮）', () => {
  const start = mainSrc.indexOf('function createWindow()')
  assert.ok(start !== -1, 'main.js 缺少 createWindow')
  const nextFn = mainSrc.indexOf('\nfunction ', start + 10)
  const body = mainSrc.slice(start, nextFn === -1 ? undefined : nextFn)
  // 注释里保留了历史方案说明，断言只看可执行代码
  const code = body.replace(/\/\/.*$/gm, '').replace(/\/\*[\s\S]*?\*\//g, '')
  assert.ok(
    code.includes('frame: false') || code.includes("titleBarStyle: 'hidden'"),
    '主窗口必须自绘标题栏（frame:false 或 titleBarStyle:hidden）'
  )
  assert.ok(
    !code.includes('titleBarOverlay'),
    '主窗口不得启用 titleBarOverlay：Windows 上透明配色不可靠，会残留一套裸原生按钮'
  )
})

test('win 段写入 exe 图标与版本元数据（进程名不能再是 Electron）', () => {
  const win = (pkg.build && pkg.build.win) || {}
  assert.ok(win.icon, 'build.win.icon 未配置')
  assert.ok(fs.existsSync(path.join(root, win.icon)), `build.win.icon 不存在：${win.icon}`)
  assert.notStrictEqual(
    win.signAndEditExecutable,
    false,
    'signAndEditExecutable=false 会跳过 rcedit，exe 仍显示 Electron；只需跳过签名请用 signExecutable=false'
  )
  assert.ok(mainSrc.includes("require('./app-identity')"), '缺少应用身份模块')
  assert.ok(
    mainSrc.includes('app.setAppUserModelId(APP_IDENTITY.aumid)'),
    'AUMID 未按构建区分（开发版会命中旧 Electron 快捷方式）'
  )
  assert.ok(
    mainSrc.includes('mainWindow.setIcon(resolveAppIconPath(__dirname))'),
    '无边框窗口创建后未显式设置品牌图标'
  )
  assert.ok(
    mainSrc.includes('resolveAppIconPath(__dirname)'),
    'BrowserWindow 未设置品牌图标（dev 模式任务栏会显示 electron 默认图标）'
  )
})

test('worker exe 写入「小钰」版本资源与品牌图标', () => {
  const spec = fs.readFileSync(
    path.join(root, '..', 'api', 'scripts', 'pyinstaller', 'worker.spec'),
    'utf-8'
  )
  assert.ok(spec.includes('FileDescription'), 'worker.spec 未写 FileDescription')
  assert.ok(spec.includes('小钰'), 'worker exe 的 FileDescription 应为「小钰 · 本机能力服务」')
  assert.ok(spec.includes('ProductName'), 'worker.spec 未写 ProductName')
  assert.ok(spec.includes('version=version'), 'EXE 未挂 version 资源')
  assert.ok(spec.includes('icon='), 'EXE 未挂品牌图标')
  assert.ok(
    spec.includes("'desktop', 'package.json'"),
    'worker 版本号必须读 desktop/package.json（单一来源）'
  )
})
