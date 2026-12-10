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
  // 切片到该函数结束（下一个顶层 function 声明处），而不是固定字符数：
  // 固定长度会随着函数内注释/新增逻辑漂移，导致断言在代码仍正确时误报
  // （2026-12-03 加窗口 close 拦截注释后即触发）。
  const nextFn = mainSrc.indexOf('\nfunction ', start + 10)
  const body = mainSrc.slice(start, nextFn === -1 ? undefined : nextFn)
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
  // 只扫模板/脚本里的真实引用：注释里提到组件名（解释「为什么不在共用件里改」）
  // 不应被判为违规（该断言曾因一行注释长期误报）。
  const codeOnly = widgetSrc
    .replace(/<style[\s\S]*?<\/style>/g, '')
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/^\s*\/\/.*$/gm, '')
  assert.ok(!codeOnly.includes('ChatComposer'), '组件内不应复用完整对话输入组件（消息流应回完整面板）')
  assert.ok(!codeOnly.includes('ConversationListView'), '组件内不应内嵌会话列表页')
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
  const nextFn = mainSrc.indexOf('\nfunction ', start + 10)
  const body = mainSrc.slice(start, nextFn === -1 ? undefined : nextFn)
  assert.ok(body.includes('WIDGET.collapsedHeight + next'), 'peek 高度必须叠加在胶囊高度上')
  assert.ok(body.includes('sanitizeStatusPeek'), 'peek 高度必须走 sanitizeStatusPeek（上限/负值归一）')
  assert.ok(body.includes('widgetStatusPeekAnchorY'), 'peek 收起后必须回到悬停前的 y')
  // 展开/收起要清空 peek，避免切形态后残留加高。
  // 断言「同一函数内两处都清空」而非固定相邻字符串：定位到 setWidgetExpanded 的
  // 函数体后再查两个赋值，插入无关语句（如落盘）不会误报。
  const expandStart = mainSrc.indexOf('function setWidgetExpanded(')
  assert.ok(expandStart !== -1, 'main.js 缺少 setWidgetExpanded')
  const expandNextFn = mainSrc.indexOf('\nfunction ', expandStart + 10)
  const expandBody = mainSrc.slice(expandStart, expandNextFn === -1 ? undefined : expandNextFn)
  assert.ok(expandBody.includes('widgetStatusPeek = 0'), 'setWidgetExpanded 必须重置 peek 高度')
  assert.ok(
    expandBody.includes('widgetStatusPeekAnchorY = null'),
    'setWidgetExpanded 必须清空 peek 锚点',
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

test('组件背景填充：主进程落盘 + IPC + preload + 渲染层接线完整', () => {
  // 主进程：函数存在、走 sanitizeWidgetBackground 钳位、落盘并广播
  const start = mainSrc.indexOf('function setWidgetBackground(')
  assert.ok(start !== -1, 'main.js 缺少 setWidgetBackground')
  const nextFn = mainSrc.indexOf('\nfunction ', start + 10)
  const body = mainSrc.slice(start, nextFn === -1 ? undefined : nextFn)
  assert.ok(
    body.includes('sanitizeWidgetBackground'),
    '背景填充必须走 sanitizeWidgetBackground（0–1，0=纯毛玻璃）',
  )
  assert.ok(body.includes('persistAppMode()'), '背景填充变更必须持久化')
  assert.ok(body.includes('broadcastAppMode()'), '背景填充变更必须广播给渲染层')
  // IPC + preload 桥
  assert.ok(
    mainSrc.includes("ipcMain.handle('widget:set-background'"),
    'main.js 必须注册 widget:set-background',
  )
  assert.ok(
    preloadSrc.includes("'widget:set-background'"),
    'preload 必须暴露 setWidgetBackground',
  )
  // 渲染层：广播载荷带 background、根容器注入 CSS 变量、我的页有滑条
  assert.ok(
    mainSrc.includes('background: appModeState.widgetBackground'),
    'appModePayload 必须下发 background',
  )
  // 必须是「背景 alpha 变量」而不是整体 opacity：
  // 早期实现用 opacity 会把文字一起虚化，用户明确否掉了那种效果。
  assert.ok(
    widgetSrc.includes("'--wv-bg-fill': String(backgroundFill)"),
    '组件根容器必须注入 --wv-bg-fill（只调背景 alpha，不碰文字）',
  )
  assert.ok(
    !widgetSrc.includes(':style="{ opacity: String('),
    '禁止再用整体 opacity 实现该滑条（会把整个组件虚化）',
  )
  assert.ok(
    widgetSrc.includes('@opacity-change="setBackgroundFill"'),
    'WidgetShell 必须接住我的页的背景填充变更',
  )
})

test('语音唤醒接线：默认词「小钰小钰」+ 桥端点 + 渲染层启动实时语音', () => {
  // 默认词与中文引擎：openwakeword 认不了中文，默认词必须走 Vosk
  const appModeSrc = fs.readFileSync(path.join(desktopRoot, 'app-mode.js'), 'utf-8')
  assert.ok(appModeSrc.includes("DEFAULT_WAKE_KEYWORD = '小钰小钰'"), '默认唤醒词必须是「小钰小钰」')
  assert.ok(
    mainSrc.includes("WAKE_WORD_ENGINE || 'sherpa_kws'"),
    '默认引擎必须是 sherpa_kws（openwakeword 不支持中文）',
  )
  // 事件不再「只写日志」：endpoint 必须指向本地 bridge 的 /wake
  assert.ok(
    mainSrc.includes('WAKE_WORD_ENDPOINT: `http://127.0.0.1:${wakeBridgePort}/wake`'),
    '唤醒事件必须 POST 到本地 bridge /wake（旧实现 endpoint 恒空）',
  )
  const bridgeSrc = fs.readFileSync(path.join(desktopRoot, 'bridge.js'), 'utf-8')
  assert.ok(bridgeSrc.includes("targets['/wake']"), 'bridge 必须注册 /wake 进程内路由')
  assert.ok(mainSrc.includes("webContents.send('desktop:wake'"), '主进程必须把唤醒广播给渲染层')
  // preload 桥：状态/开关/配置/探测/事件缺一即断链
  for (const api of ['wakeStatus:', 'wakeEnable:', 'wakeDisable:', 'wakeConfigure:', 'wakeProbe:', 'onWake:']) {
    assert.ok(preloadSrc.includes(api), `preload 缺少 ${api}`)
  }
  // 渲染层消费者：组件模式启动实时语音、完整面板进入语音态
  assert.ok(widgetSrc.includes('bridge?.onWake?.('), '组件必须消费唤醒事件')
  const homeSrc = fs.readFileSync(
    path.join(repoRoot, 'ui', 'src', 'user', 'views', 'pages', 'HomeView.vue'),
    'utf-8',
  )
  assert.ok(homeSrc.includes('onWake'), '完整面板必须消费唤醒事件（进入实时语音）')
  // 设置页：平台登录按钮不得回到设置里（登录只走对话内按需卡片）
  const panelSrc = fs.readFileSync(
    path.join(repoRoot, 'ui', 'src', 'user', 'components', 'DesktopClientPanel.vue'),
    'utf-8',
  )
  assert.ok(!panelSrc.includes('platformLogin('), '设置页不得提供平台登录按钮')
  assert.ok(panelSrc.includes('wakeProbe'), '设置页必须展示唤醒就绪状态（未就绪给原因）')
})

test('声纹接线：模型随包 + 本机提取 + 云端同步入口 + 唤醒时校验', () => {
  // 模型随包（KWS 三件套 + speaker），缺席时安装包里的唤醒/声纹不可用
  const kwsDir = path.join(desktopRoot, 'vendor', 'wake-models', 'kws')
  for (const name of [
    'tokens.txt',
    'keywords.txt',
    'encoder-epoch-99-avg-1-chunk-16-left-64.int8.onnx',
    'decoder-epoch-99-avg-1-chunk-16-left-64.int8.onnx',
    'joiner-epoch-99-avg-1-chunk-16-left-64.int8.onnx',
  ]) {
    assert.ok(fs.existsSync(path.join(kwsDir, name)), `缺少唤醒模型文件 ${name}`)
  }
  assert.ok(
    fs.existsSync(path.join(desktopRoot, 'vendor', 'wake-models', 'speaker-campplus-zh-cn-16k.onnx')),
    '缺少声纹模型 speaker-campplus-zh-cn-16k.onnx',
  )
  // 打包配置：extraResources 带上 wake-models
  const pkg = JSON.parse(fs.readFileSync(path.join(desktopRoot, 'package.json'), 'utf-8'))
  assert.ok(
    (pkg.build.extraResources || []).some((item) => item.to === 'wake-models'),
    'extraResources 必须包含 wake-models',
  )
  // 主进程：IPC 与模型路径
  for (const handler of [
    "ipcMain.handle('voiceprint:status'",
    "ipcMain.handle('voiceprint:enroll'",
    "ipcMain.handle('voiceprint:cache'",
    "ipcMain.handle('voiceprint:clear-local'",
    "ipcMain.handle('voiceprint:verify'",
  ]) {
    assert.ok(mainSrc.includes(handler), `main.js 缺少 ${handler}`)
  }
  assert.ok(mainSrc.includes('speaker-campplus-zh-cn-16k.onnx'), 'main.js 必须指向随包声纹模型')
  assert.ok(mainSrc.includes('WAKE_LISTEN'), '仅录入时必须用 WAKE_LISTEN=0（不占麦克风）')
  // preload 暴露
  for (const api of [
    'voiceprintStatus:',
    'voiceprintEnroll:',
    'voiceprintCache:',
    'voiceprintClearLocal:',
    'voiceprintVerify:',
  ]) {
    assert.ok(preloadSrc.includes(api), `preload 缺少 ${api}`)
  }
  // 设置页：声纹区块 + 云端同步（只存向量）
  const panelSrc = fs.readFileSync(
    path.join(repoRoot, 'ui', 'src', 'user', 'components', 'DesktopClientPanel.vue'),
    'utf-8',
  )
  assert.ok(panelSrc.includes('voiceprintCloud'), '设置页必须展示云端声纹状态')
  assert.ok(panelSrc.includes('getVoiceprintVector'), '设置页必须从云端拉取向量同步到本机')
  const workerSrc = fs.readFileSync(
    path.join(repoRoot, 'api', 'scripts', 'wake_word_worker.py'),
    'utf-8',
  )
  assert.ok(workerSrc.includes('SpeakerEmbeddingExtractor'), 'worker 必须用 sherpa 声纹提取器')
  assert.ok(workerSrc.includes('voiceprint.verify('), '唤醒命中时必须做声纹校验')
})

test('产物下载：桌面端走「另存为」保存到本机（不弹浏览器下载）', () => {
  assert.ok(
    mainSrc.includes("ipcMain.handle('desktop:save-file'"),
    'main.js 必须注册 desktop:save-file',
  )
  assert.ok(mainSrc.includes('dialog.showSaveDialog'), '保存文件必须弹系统另存为对话框')
  assert.ok(mainSrc.includes("desktop:save-progress"), '保存进度必须回传渲染层')
  assert.ok(mainSrc.includes("'http:'") && mainSrc.includes("'https:'"), '只允许 http(s) 下载')
  assert.ok(preloadSrc.includes('saveFile:'), 'preload 必须暴露 saveFile')
  assert.ok(preloadSrc.includes('onSaveProgress:'), 'preload 必须暴露下载进度订阅')
  const downloadUtil = fs.readFileSync(
    path.join(repoRoot, 'ui', 'src', 'shared', 'utils', 'download-artifact.ts'),
    'utf-8',
  )
  assert.ok(downloadUtil.includes('bridge.saveFile'), '下载工具必须优先走桌面保存桥')
  assert.ok(downloadUtil.includes('resolveArtifactFilename'), '必须用可读文件名')
  assert.ok(
    downloadUtil.includes('showSaveFilePicker'),
    'Web 端应优先用 File System Access API（用户选保存位置）',
  )
  const aiMessage = fs.readFileSync(
    path.join(repoRoot, 'ui', 'src', 'shared', 'components', 'AiMessage.vue'),
    'utf-8',
  )
  assert.ok(aiMessage.includes('downloadArtifactPart'), '产物卡片必须接入统一下载实现')
  assert.ok(
    !aiMessage.includes('target="_blank"\n                  rel="noopener noreferrer"'),
    '产物下载不应再以新窗口直链打开',
  )
})
