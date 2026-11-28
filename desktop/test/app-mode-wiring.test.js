const { test } = require('node:test')
const assert = require('node:assert')
const fs = require('node:fs')
const path = require('node:path')

/**
 * PC 客户端形态（完整面板 ↔ 组件）接线守卫。
 *
 * 为什么用源码断言：main.js 依赖 electron 无法直接 require；历史缺陷反复出现在
 * 「代码写好了但没接线」——这里对关键接线点做结构断言，防止后续改动把互斥、
 * 托盘入口或 Web 隔离悄悄拆掉。
 */
const desktopRoot = path.join(__dirname, '..')
const repoRoot = path.join(desktopRoot, '..')
const mainSrc = fs.readFileSync(path.join(desktopRoot, 'main.js'), 'utf-8')
const traySrc = fs.readFileSync(path.join(desktopRoot, 'tray.js'), 'utf-8')
const preloadSrc = fs.readFileSync(path.join(desktopRoot, 'preload.js'), 'utf-8')
const routerSrc = fs.readFileSync(path.join(repoRoot, 'ui', 'src', 'router', 'index.ts'), 'utf-8')
const widgetSrc = fs.readFileSync(
  path.join(repoRoot, 'ui', 'src', 'widget', 'WidgetShell.vue'),
  'utf-8',
)

test('形态切换只有一个实现（switchAppMode）：切组件隐藏主窗、切完整隐藏组件', () => {
  const start = mainSrc.indexOf('function switchAppMode(')
  assert.ok(start !== -1, 'main.js 缺少 switchAppMode（互斥必须单一实现）')
  const body = mainSrc.slice(start, start + 1600)
  assert.ok(body.includes('mainWindow.hide()'), '切到组件时必须隐藏完整面板主窗口')
  assert.ok(body.includes('widgetWindow.hide()'), '切到完整面板时必须隐藏组件窗口')
  assert.ok(body.includes('createWidgetWindow()'), '切到组件时必须确保组件窗口已创建')
  assert.ok(body.includes('showMainWindow()'), '切到完整面板时必须显示主窗口')
  // 同一个函数里保存并广播，避免各处各自维护状态
  assert.ok(body.includes('persistAppMode()'), '切换后必须持久化 app_mode')
  assert.ok(body.includes('broadcastAppMode()'), '切换后必须广播给渲染进程同步 UI')
})

test('组件窗口参数：无边框 / 透明 / 置顶 / 不占任务栏 / 展开可调尺寸', () => {
  const start = mainSrc.indexOf('function createWidgetWindow(')
  assert.ok(start !== -1, 'main.js 缺少 createWidgetWindow')
  const body = mainSrc.slice(start, start + 3200)
  for (const token of [
    'frame: false',
    'transparent: true',
    'alwaysOnTop: appModeState.widgetPinned',
    'skipTaskbar: true',
  ]) {
    assert.ok(body.includes(token), `组件窗口缺少 ${token}`)
  }
  assert.ok(
    body.includes('widgetWindow.setAlwaysOnTop(appModeState.widgetPinned'),
    '组件窗口创建时必须按持久化的置顶状态设置 floating 层级',
  )
  // 尺寸可调：展开态允许拉宽/拉高并记忆；收起态锁定为胶囊
  assert.ok(body.includes('resizable: widgetExpanded'), '组件窗口应仅在展开态允许调整尺寸')
  assert.ok(mainSrc.includes('widgetWindow.setResizable(widgetExpanded)'), '展开/收起必须切换可调状态')
  assert.ok(body.includes("#/widget"), '组件窗口必须加载 /widget 页面')
  assert.ok(body.includes("widgetWindow.on('move'"), '组件窗口必须监听 move 以记住位置')
  assert.ok(body.includes("widgetWindow.on('resize'"), '组件窗口必须监听 resize 以记住尺寸')
  assert.ok(body.includes('sanitizeWidgetPosition'), '组件位置必须走 sanitizeWidgetPosition（越界回落）')
})

test('托盘：两种形态可切换 + 教程重播（右键重建菜单保证勾选最新）', () => {
  for (const token of ['显示完整面板', '显示组件', '重新播放新手教程', "tray.on('right-click'", 'type: \'radio\'']) {
    assert.ok(traySrc.includes(token), `tray.js 缺少 ${token}`)
  }
  assert.ok(mainSrc.includes('getAppMode: () => appModeState.mode'), '托盘必须读取主进程当前模式')
  assert.ok(mainSrc.includes('onSwitchMode: (mode) => switchAppMode(mode)'), '托盘切换必须走 switchAppMode')
})

test('preload 暴露形态桥接：渲染进程不得自行 hide/show', () => {
  for (const api of [
    'getAppMode',
    'switchAppMode',
    'completeAppOnboarding',
    'setWidgetExpanded',
    'openInFullPanel',
    'onAppModeChanged',
    'onReplayTutorial',
    'onNavigate',
  ]) {
    assert.ok(preloadSrc.includes(`${api}:`), `preload 缺少 ${api}`)
  }
})

test('组件页仅 Electron 可达：路由守卫 + 组件内切完整面板', () => {
  const routeIndex = routerSrc.indexOf("path: '/widget'")
  assert.ok(routeIndex !== -1, '缺少 /widget 路由')
  const routeBlock = routerSrc.slice(routeIndex, routeIndex + 420)
  assert.ok(routeBlock.includes('isDesktopAppModeAvailable()'), '/widget 必须有 Electron 守卫（Web 不暴露）')
  assert.ok(routeBlock.includes("{ path: '/home' }"), '非 Electron 访问 /widget 必须回完整面板首页')
  assert.ok(widgetSrc.includes("openInFullPanel"), '组件内点会话/新对话必须切完整面板打开')
  assert.ok(widgetSrc.includes("switchAppMode?.('full')"), '组件底部必须能切回完整面板')
})

test('组件不得自成第三形态：不渲染完整对话页/消息流', () => {
  assert.ok(!widgetSrc.includes('ChatComposer'), '组件内不应复用完整对话输入组件（消息流应回完整面板）')
  assert.ok(!widgetSrc.includes('ConversationListView'), '组件内不应内嵌会话列表页')
})

test('收起态状态栏悬停：IPC + preload + 主进程加高接线完整', () => {
  // 渲染层要临时加高窗口展示任务列表：桥接缺失会表现为「悬停列表被 54px 窗口裁掉」。
  assert.ok(
    preloadSrc.includes("setWidgetStatusPeek: (height) => ipcRenderer.invoke('widget:set-status-peek', height)"),
    'preload 必须暴露 setWidgetStatusPeek',
  )
  assert.ok(
    mainSrc.includes("ipcMain.handle('widget:set-status-peek'"),
    'main.js 必须注册 widget:set-status-peek',
  )
  const start = mainSrc.indexOf('function setWidgetStatusPeek(')
  assert.ok(start !== -1, 'main.js 缺少 setWidgetStatusPeek')
  const body = mainSrc.slice(start, start + 1200)
  assert.ok(body.includes('WIDGET.collapsedHeight + next'), 'peek 高度必须叠加在胶囊高度上')
  assert.ok(body.includes('sanitizeStatusPeek'), 'peek 高度必须走 sanitizeStatusPeek（上限/负值归一）')
  assert.ok(body.includes('widgetStatusPeekAnchorY'), 'peek 收起后必须回到悬停前的 y')
  // 展开/收起要清空 peek，避免切形态后残留加高
  assert.ok(
    mainSrc.includes('widgetStatusPeek = 0\n  widgetStatusPeekAnchorY = null'),
    'setWidgetExpanded 必须重置 peek 高度',
  )
  assert.ok(widgetSrc.includes('setWidgetStatusPeek'), 'WidgetShell 必须调用 setWidgetStatusPeek')
  assert.ok(widgetSrc.includes('openStatusPeek'), 'WidgetShell 必须绑定状态栏悬停展开')
})

test('组件置顶铆钉：默认选中 + IPC/preload/持久化接线完整', () => {
  const appModeSrc = fs.readFileSync(path.join(desktopRoot, 'app-mode.js'), 'utf-8')
  // 默认置顶（缺省字段视为选中），显式关闭才取消
  assert.ok(
    appModeSrc.includes('widgetPinned: state.widgetPinned !== false'),
    'app-mode.js 必须默认置顶（缺省字段 = true）',
  )
  assert.ok(
    preloadSrc.includes("setWidgetPinned: (pinned) => ipcRenderer.invoke('widget:set-pinned', pinned)"),
    'preload 必须暴露 setWidgetPinned',
  )
  assert.ok(
    mainSrc.includes("ipcMain.handle('widget:set-pinned'"),
    'main.js 必须注册 widget:set-pinned',
  )
  const start = mainSrc.indexOf('function setWidgetPinned(')
  assert.ok(start !== -1, 'main.js 缺少 setWidgetPinned')
  const body = mainSrc.slice(start, start + 1200)
  assert.ok(
    body.includes('widgetWindow.setAlwaysOnTop(appModeState.widgetPinned'),
    '切换置顶必须同步窗口层级（floating / 普通）',
  )
  assert.ok(body.includes('persistAppMode()'), '置顶切换必须持久化（重启后保持）')
  assert.ok(body.includes('broadcastAppMode()'), '置顶切换必须广播给渲染层同步铆钉状态')
  assert.ok(
    mainSrc.includes('pinned: appModeState.widgetPinned'),
    'app:mode-changed 载荷必须携带 pinned，渲染层才能同步',
  )
  assert.ok(widgetSrc.includes('togglePinned'), 'WidgetShell 必须提供铆钉切换入口')
  assert.ok(widgetSrc.includes('setWidgetPinned'), 'WidgetShell 必须调用 setWidgetPinned')
  assert.ok(widgetSrc.includes('wv-pin'), 'WidgetShell 必须渲染置顶铆钉按钮')
})
