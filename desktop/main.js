const { app, BrowserWindow, ipcMain, shell, safeStorage, Notification, session, Menu, screen, dialog } = require('electron')
const { spawn, execSync } = require('child_process')
const net = require('net')
const crypto = require('crypto')
const path = require('path')
const fs = require('fs')
const { createBridge } = require('./bridge')
const localFileService = require('./local-file-service')
const {
  loadServerConfig,
  resolveDefaultEntryOrigin,
} = require('./server-config')
const { createCredentialStore } = require('./credential-store')
const {
  loadOrCreateDeviceId,
  resolveBridgePublicOrigin,
  resolveDeviceName,
  resolveSystemInfo,
  registerDevice,
  revokeDevice,
} = require('./device-registry')
const {
  startCuaDriver,
  stopCuaDriver,
  cuaDriverStatus,
  resolveCuaDriverExe,
} = require('./cua-driver-host')
const { resolveAppIdentity } = require('./app-identity')
const { createTray } = require('./tray')
const { resolveAppIconPath } = require('./tray-icon')
const { setupUpdater, configureUpdater, checkForUpdates, schedulePeriodicChecks, autoUpdater } = require('./updater')
const { computeWindowOptions, loadState, saveState } = require('./window-state')
const {
  WIDGET,
  DEFAULT_WAKE_KEYWORD,
  DEFAULT_WIDGET_PINNED,
  loadAppMode,
  normalizeMode,
  sanitizeStatusPeek,
  sanitizeWidgetBackground,
  sanitizeWidgetPosition,
  sanitizeWidgetSize,
  sanitizeWakeKeyword,
  saveAppMode,
} = require('./app-mode')
const { createDeviceGateway } = require('./device-gateway')

// 应用身份（开发版 / 生产版）单一权威：AUMID 必须与安装包 appId 一致，
// 否则 Windows 会找旧 Electron 快捷方式，任务栏显示默认图标、进程组显示 Electron。
const APP_IDENTITY = resolveAppIdentity({
  appName: app.getName(),
  exeName: path.basename(process.execPath),
  packaged: app.isPackaged,
})
// 显示名按构建区分；userData 必须保持历史目录，避免登录态/device-id 丢失。
// 未打包开发（npm start）继续使用 yujianwo-desktop，与安装版 Dev 的 -dev 分开。
const APP_USER_DATA_DIR_NAME = app.isPackaged
  ? APP_IDENTITY.userDataDirName
  : 'yujianwo-desktop'
app.setName(APP_IDENTITY.displayName)
app.setPath(
  'userData',
  path.join(app.getPath('appData'), APP_USER_DATA_DIR_NAME),
)

// 内置入口：开发版安装包（「钰见我 Dev」）默认连本机后端，生产版连生产域名；
// 显式 DESKTOP_ENTRY_ORIGIN 仍优先（本地 npm start 调试用）。
const RESOLVED_ENTRY_ORIGIN = resolveDefaultEntryOrigin({
  appName: app.getName(),
  packaged: app.isPackaged,
})
const {
  DEFAULT_LOGIN_TIMEOUT_MS,
  PLATFORM_LOGIN_POLL_INTERVAL_MS,
  buildLoginWindowOptions,
  buildStorageState,
  filterPlatformCookies,
  resolvePlatformPartition,
} = require('./platform-login')
const {
  buildCaptionWithTopics,
  buildExtractionScript,
  buildLoginStateScript,
  buildQrRectScript,
  collectNoteLinks,
  describePublishResult,
  isLoginStateResolved,
  looksLikeLoginRequired,
  resolveLocalKbRoot,
  resolvePublishConfig,
  resolveWorksUrls,
} = require('./platform-works')

let mainWindow = null
let workers = new Map()
let bridgeServer = null
// 桥是否成功绑定端口（listen 的 error 处理据此拒绝注册设备凭据）
let bridgeBound = false
let tray = null
let deviceHeartbeatTimer = null
let isQuitting = false

let credentialStore = null
// 凭证失效提示只发一次（心跳每 60s 重试，避免通知刷屏）
let credentialInvalidNotified = false
let desktopRuntimeConfig = null
let desktopConfigCache = null
let serverConfigCachePath = null
let serverConfigRefreshing = false
let windowStateFilePath = null
let appModeFilePath = null
/** PC 客户端形态：widget（组件，默认）| full（完整面板）；两者互斥显示。 */
let appModeState = {
  mode: 'widget',
  chosen: false,
  tutorialDone: false,
  // 组件窗口置顶：默认开启；用户在组件右下角铆钉上取消后允许被其他窗口覆盖。
  widgetPinned: DEFAULT_WIDGET_PINNED,
  widgetPosition: null,
  widgetSize: { width: 560, height: 780 },
  // 展开态与背景填充不透明度落盘（2026-12-03）：重建窗口后回到用户上次的形态与观感
  widgetExpanded: false,
  widgetBackground: 1,
  // 语音唤醒（2026-12-10）：默认关闭；开启后常驻监听「小钰小钰」。
  wakeEnabled: false,
  wakeKeyword: DEFAULT_WAKE_KEYWORD,
}
// 剪贴板 IPC 与右键菜单（2026-11-22）：Electron 默认没有右键菜单，且 file:// 窗口
// 里 navigator.clipboard 不可用——组件里复制按钮因此完全无效、右键也没有"复制/粘贴"。
{
  const { ipcMain, clipboard, Menu } = require('electron')
  try {
    ipcMain.handle('clipboard:write', (_event, text) => {
      clipboard.writeText(String(text ?? ''))
      return true
    })
    ipcMain.handle('clipboard:read', () => clipboard.readText())
  } catch (error) {
    console.warn('[desktop] 注册剪贴板 IPC 失败', error)
  }

  const attachContextMenu = (win) => {
    if (!win || win.isDestroyed()) return
    win.webContents.on('context-menu', (_event, params) => {
      const template = []
      const hasSelection = Boolean(params.selectionText && params.selectionText.trim())
      const isEditable = Boolean(params.isEditable)
      if (hasSelection) {
        template.push({ role: 'copy', label: '复制' })
      }
      if (isEditable) {
        template.push(
          { role: 'cut', label: '剪切', enabled: hasSelection },
          { role: 'paste', label: '粘贴' },
        )
      }
      template.push({ role: 'selectAll', label: '全选' })
      if (!template.length) return
      Menu.buildFromTemplate(template).popup({ window: win })
    })
  }
  global.__attachDesktopContextMenu = attachContextMenu
}

let widgetWindow = null
// 唤醒词：bridge 端口与 worker 是否由用户开启（设置页开关）
let wakeBridgePort = Number(process.env.DESKTOP_BRIDGE_PORT || 9876)
// 声纹接口（worker 内 HTTP）端口与 token；端口在 ready 阶段探测后落定
let wakeHttpPort = 0
let wakeHttpToken = ''
let wakeHttpIdleTimer = null
// 唤醒监听自愈：异常退出后自动重启（带退避与次数上限，避免坏配置无限重启）
let wakeRestartTimer = null
let wakeRestartAttempts = []
let widgetExpanded = false
// 收起态状态栏悬停展开的额外高度（0=胶囊基准高度）；不写入尺寸记忆。
let widgetStatusPeek = 0
let widgetStatusPeekAnchorY = null
let widgetMoveTimer = null
let deviceIdFilePath = null
let bridgeAccessInfo = null
// 设备网关（云端 → 设备 常驻下行通道）：注册成功后启动，登出/退出时停止。
let deviceGateway = null

// ---------------------------------------------------------------------------
// 电脑接管（对标 ZCode Computer Use：按需降级 + 幽灵光标）
//
// 不是常驻开关：cua-driver 的后台控制（不抢焦点、不动真实鼠标）是默认方案；
// 只有它对某些程序做不到（自绘控件、游戏、部分 Java/Electron 应用）时，Agent
// 才**自动降级**到前台 GUI（pyautogui，真实鼠标键盘）。覆盖层因此是
// **动作驱动**的：第一个前台动作出现时才创建，最后一个动作结束后空闲
// `COMPUTER_GUI_IDLE_MS` 自动销毁——操作完就消失，不留常驻状态。
//
// 开关的语义只剩「允不允许自动降级」：
// - `auto`（默认）：允许，前台动作照常执行并显示状态条（用户可随时点「停止」）
// - `off`：禁止，前台动作返回 needs_takeover（`code` 契约），Agent 只能改用后台方案或告知用户
//
// 状态全部在主进程内存：不落库、不跨设备、不跨重启。
// ---------------------------------------------------------------------------
/** 最后一个前台动作结束后，覆盖层自动消失的等待时间 */
const COMPUTER_GUI_IDLE_MS = 4000
/** 前台操作策略：auto=允许自动降级 / off=禁止（只能后台控制） */
let computerForegroundMode = 'auto'
/** GUI 活动会话：由前台动作上报驱动，空闲后自动结束 */
const computerGuiSession = { active: false, lastActivityAt: 0, idleTimer: null }
/** 覆盖层窗口（全屏透明置顶，画状态条 + 幽灵光标） */
let computerOverlayWindow = null
/** 最近一次动作（覆盖层刚建好时补发，避免错过首帧） */
let lastComputerActivity = null
/** 覆盖层渲染层是否已就绪（未就绪时先缓存，ready 后补发） */
let computerOverlayReady = false

// Windows 任务栏 / 通知中心的应用身份，与 electron-builder 的 appId 保持一致；
// 开发版必须用 .dev，否则会命中旧 Electron 快捷方式（任务栏默认图标/进程组 Electron）。
app.setAppUserModelId(APP_IDENTITY.aumid)

// ── 单实例：同一用户只允许一个桌面端进程 ─────────────────────────────────────
// 关闭窗口只是隐藏到托盘（见 createWindow 的 close 处理），用户很容易在「以为
// 退出了」的状态下再次双击快捷方式。若放行第二个实例，它会重新探测 8765-8768
// 端口并尝试占用 9876：轻则 worker 端口顺延、本机能力时好时坏（旧实例 token
// 对不上），重则桥绑定失败、服务端凭据被污染。因此第二个实例必须立刻退出，
// 并把第一个实例（可能正缩在托盘里）的窗口唤到前台。
const hasSingleInstanceLock = app.requestSingleInstanceLock()
if (!hasSingleInstanceLock) {
  console.log('[desktop] 已有钰见我实例在运行，唤醒其窗口后退出')
  app.quit()
} else {
  app.on('second-instance', () => {
    // 第一个实例可能还在启动（尚未 whenReady）：它会在 ready-to-show 时自行显示窗口，
    // 这里只处理已就绪的场景，避免在 app ready 之前创建 BrowserWindow。
    if (app.isReady()) showActiveWindow()
  })
}

function randomToken() {
  return crypto.randomBytes(24).toString('hex')
}

function pythonBin() {
  return process.env.DESKTOP_PYTHON || 'python'
}

function workerScript() {
  // dev 模式（无打包 exe）统一走 worker_super：与打包版同一入口，
  // 保证宿主存活看门狗（YUJIANWO_HOST_PID）在开发环境同样生效。
  const apiDir = path.resolve(__dirname, '..', 'api')
  return path.join(apiDir, 'scripts', 'worker_super.py')
}

function notify(title, body) {
  try {
    if (Notification.isSupported()) {
      new Notification({ title, body }).show()
    }
  } catch (err) {
    console.warn(`[desktop] notification failed: ${err.message}`)
  }
}

function showMainWindow() {
  // 托盘驻留期间窗口只是 hide，不会销毁；但若因异常走到 closed（mainWindow=null），
  // 二次启动/点击托盘仍应能重新把页面拉回来，而不是什么都不发生。
  if (!mainWindow) {
    if (app.isReady()) createWindow()
    return
  }
  if (mainWindow.isMinimized()) mainWindow.restore()
  mainWindow.show()
  mainWindow.focus()
}

/**
 * 显示「当前模式」对应的窗口（托盘点击 / 二次启动统一入口）。
 * 组件模式下主窗口保持隐藏，反之亦然——同一时刻只允许一个窗口可见。
 */
function showActiveWindow() {
  if (appModeState.mode === 'widget') {
    createWidgetWindow()
    if (widgetWindow && !widgetWindow.isDestroyed()) {
      widgetWindow.show()
      widgetWindow.focus()
    }
    return
  }
  showMainWindow()
}

function persistAppMode() {
  if (!appModeFilePath) return
  saveAppMode(appModeFilePath, appModeState)
}

// ---------------------------------------------------------------------------
// 语音唤醒（2026-12-10）
//
// 链路：wake word worker（本地麦克风 + Vosk 中文识别）→ bridge `/wake`
// → 主进程把当前窗口拉到前台并广播 `desktop:wake` → 渲染层启动实时语音。
//
// 与旧实现的差别：旧代码 endpoint 永远为空（事件只写日志）、默认词是英文
// 「hey yujianwo」、且没有任何渲染层消费者——开关打开了也不会发生任何事。
// ---------------------------------------------------------------------------
function wakeModelPaths() {
  // 开发版从 desktop/vendor 读；打包版由 electron-builder extraResources 放到
  // resources/wake-models（见 package.json build.extraResources）
  const packaged = path.join(process.resourcesPath || '', 'wake-models')
  const dev = path.join(__dirname, 'vendor', 'wake-models')
  const root = fs.existsSync(packaged) ? packaged : dev
  return {
    root,
    kwsDir: path.join(root, 'kws'),
    voiceprintModel: path.join(root, 'speaker-campplus-zh-cn-16k.onnx'),
  }
}

function wakeSettings() {
  const models = wakeModelPaths()
  return {
    enabled: Boolean(appModeState.wakeEnabled),
    keyword: sanitizeWakeKeyword(appModeState.wakeKeyword),
    engine: String(process.env.WAKE_WORD_ENGINE || 'sherpa_kws').trim() || 'sherpa_kws',
    voskModel: String(process.env.WAKE_WORD_VOSK_MODEL || '').trim(),
    kwsDir: models.kwsDir,
    kwsKeywordsFile: path.join(models.kwsDir, 'keywords.txt'),
    voiceprintModel: models.voiceprintModel,
    voiceprintCache: path.join(app.getPath('userData'), 'voiceprint.json'),
  }
}

function wakeWorkerEnv(listen) {
  const cfg = wakeSettings()
  return {
    WAKE_WORD_TOKEN: tokens.bridge,
    WAKE_WORD_KEYWORD: cfg.keyword,
    WAKE_WORD_ENGINE: cfg.engine,
    WAKE_WORD_VOSK_MODEL: cfg.voskModel,
    WAKE_KWS_DIR: cfg.kwsDir,
    WAKE_KWS_KEYWORDS_FILE: cfg.kwsKeywordsFile,
    WAKE_VOICEPRINT_MODEL: cfg.voiceprintModel,
    WAKE_VOICEPRINT_CACHE: cfg.voiceprintCache,
    WAKE_HTTP_PORT: String(wakeHttpPort || 0),
    WAKE_HTTP_TOKEN: wakeHttpToken,
    WAKE_LISTEN: listen ? '1' : '0',
    WAKE_WORD_ENDPOINT: `http://127.0.0.1:${wakeBridgePort}/wake`,
  }
}

function wakeStatusPayload() {
  const child = workers.get('wake')
  return {
    running: Boolean(child && !child.killed),
    ...wakeSettings(),
  }
}

/** 启动唤醒 worker；`listen=false` 时只开声纹 HTTP 接口（不占麦克风）。 */
function startWakeWordWorker(listen = true) {
  if (workers.has('wake') && !workers.get('wake').killed) return true
  startWorker('wake', wakeWorkerEnv(listen))
  if (!listen) scheduleWakeIdleStop()
  return true
}

function stopWakeWordWorker() {
  if (wakeHttpIdleTimer) {
    clearTimeout(wakeHttpIdleTimer)
    wakeHttpIdleTimer = null
  }
  stopWorker('wake')
}

/** 仅录入/同步声纹时启动的 worker：空闲 60s 自动停，避免白占内存。 */
function scheduleWakeIdleStop() {
  if (wakeHttpIdleTimer) clearTimeout(wakeHttpIdleTimer)
  wakeHttpIdleTimer = setTimeout(() => {
    wakeHttpIdleTimer = null
    if (!wakeSettings().enabled) stopWorker('wake')
  }, 60 * 1000)
}

/** 确保有一个「不监听麦克风」的 worker 用来处理声纹录入/缓存请求。 */
function ensureVoiceprintWorker() {
  if (workers.has('wake') && !workers.get('wake').killed) {
    if (wakeHttpIdleTimer) clearTimeout(wakeHttpIdleTimer)
    if (!wakeSettings().enabled) scheduleWakeIdleStop()
    return true
  }
  return startWakeWordWorker(false)
}

async function callWakeHttp(pathname, { body = null, method = 'POST' } = {}) {
  if (!wakeHttpPort) throw new Error('声纹接口未就绪')
  ensureVoiceprintWorker()
  const response = await fetch(`http://127.0.0.1:${wakeHttpPort}${pathname}`, {
    method,
    headers: {
      Authorization: `Bearer ${wakeHttpToken}`,
      ...(body && typeof body !== 'string' && !Buffer.isBuffer(body)
        ? { 'Content-Type': 'application/json' }
        : {}),
    },
    body: body == null ? undefined : body,
  })
  const text = await response.text()
  let payload = {}
  try {
    payload = JSON.parse(text)
  } catch {
    payload = { ok: false, error: text || 'bad_response' }
  }
  if (!response.ok || payload.ok === false) {
    throw new Error(String(payload.error || `voiceprint_http_${response.status}`))
  }
  return payload
}

/** 唤醒事件：把当前模式的窗口拉到前台，并广播给渲染层启动实时语音。 */
function handleWakeEvent(payload) {
  try {
    showActiveWindow()
    const targets = [widgetWindow, mainWindow].filter(
      (win) => win && !win.isDestroyed(),
    )
    for (const win of targets) {
      win.webContents.send('desktop:wake', {
        keyword: String((payload && payload.keyword) || wakeSettings().keyword),
        engine: String((payload && payload.engine) || wakeSettings().engine),
      })
    }
    return { ok: true }
  } catch (error) {
    return { ok: false, error: error && error.message ? error.message : 'wake_failed' }
  }
}

/** 探测唤醒/声纹就绪：worker 走 `WAKE_WORD_PROBE=1` 输出 JSON 后退出。 */
function probeWakeReadiness() {
  const command = workerCommand('wake')
  if (!command) {
    return { ready: false, reason: '唤醒词 worker 不可用（缺少打包 exe 且脚本不存在）' }
  }
  const cfg = wakeSettings()
  const { spawnSync } = require('child_process')
  const result = spawnSync(command.cmd, command.args, {
    env: { ...process.env, ...wakeWorkerEnv(false), WAKE_WORD_PROBE: '1' },
    encoding: 'utf-8',
    timeout: 15000,
  })
  const stdout = String(result.stdout || '').trim()
  const line = stdout.split(String.fromCharCode(10)).filter(Boolean).pop() || ''
  try {
    return JSON.parse(line)
  } catch {
    return {
      ready: false,
      reason: line || String(result.stderr || '').trim() || '唤醒词探测失败',
      engine: cfg.engine,
      keyword: cfg.keyword,
    }
  }
}

function appModePayload() {
  return {
    mode: appModeState.mode,
    chosen: appModeState.chosen,
    tutorialDone: appModeState.tutorialDone,
    // 组件展开态：渲染层据此同步（从完整面板切回时默认收起，
    // 若渲染层自认为仍是展开会显示一条被压扁的面板）
    expanded: appModeState.mode === 'widget' && widgetExpanded,
    // 置顶开关：组件右下角铆钉的状态以主进程为唯一权威
    pinned: appModeState.widgetPinned,
    // 背景填充不透明度（0–1）：渲染层据此设 CSS 变量控制背景层 alpha，
    // 文字/边框不受影响（0=纯毛玻璃，1=完整主题底色）
    background: appModeState.widgetBackground,
  }
}

function broadcastAppMode() {
  const payload = appModePayload()
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) win.webContents.send('app:mode-changed', payload)
  }
}

/** 组件窗口：无边框置顶悬浮胶囊；位置可拖动并记住（越界回落主屏顶部居中）。 */
/**
 * 覆盖层窗口范围：所有显示器的并集。
 *
 * 为什么不用主窗口 bounds：接管期间用户可能把目标窗口拖到第二块屏，
 * 光标轨迹要能画到那块屏上；只覆盖主屏会让光标"消失"。
 */
function computeOverlayBounds() {
  const displays = screen.getAllDisplays()
  if (!Array.isArray(displays) || displays.length === 0) {
    return screen.getPrimaryDisplay().bounds
  }
  let left = Infinity
  let top = Infinity
  let right = -Infinity
  let bottom = -Infinity
  for (const display of displays) {
    const b = display.bounds
    left = Math.min(left, b.x)
    top = Math.min(top, b.y)
    right = Math.max(right, b.x + b.width)
    bottom = Math.max(bottom, b.y + b.height)
  }
  return { x: left, y: top, width: right - left, height: bottom - top }
}

/** 前台策略 + GUI 会话快照（设置页与覆盖层共用）。 */
function computerForegroundSnapshot() {
  return {
    /** auto=允许自动降级到前台 GUI / off=只允许后台控制 */
    mode: computerForegroundMode,
    /** 当前是否有前台 GUI 动作正在执行（决定覆盖层是否可见） */
    active: Boolean(computerGuiSession.active),
  }
}

/** 广播状态给所有窗口（主窗口设置页 + 覆盖层都要同步）。 */
function broadcastComputerForegroundState() {
  const payload = computerForegroundSnapshot()
  for (const win of BrowserWindow.getAllWindows()) {
    try {
      if (!win.isDestroyed()) win.webContents.send('computer:foreground-state', payload)
    } catch {
      /* 窗口正在销毁：忽略 */
    }
  }
}

/** 创建/复用覆盖层窗口。只在前台 GUI 动作开始时调用。 */
function ensureComputerOverlay() {
  if (computerOverlayWindow && !computerOverlayWindow.isDestroyed()) {
    computerOverlayWindow.showInactive()
    return computerOverlayWindow
  }
  const bounds = computeOverlayBounds()
  computerOverlayReady = false
  computerOverlayWindow = new BrowserWindow({
    x: bounds.x,
    y: bounds.y,
    width: bounds.width,
    height: bounds.height,
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    hasShadow: false,
    roundedCorners: false,
    resizable: false,
    movable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    // 不抢焦点：用户还要继续用手里的程序，覆盖层只是"显示给自己看"
    focusable: false,
    alwaysOnTop: true,
    show: false,
    title: '小钰 · 电脑操作',
    icon: resolveAppIconPath(__dirname),
    webPreferences: {
      preload: path.join(__dirname, 'computer-overlay-preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })
  // screen-saver 层：盖住普通置顶窗口，但不进入全屏演示/游戏独占层
  computerOverlayWindow.setAlwaysOnTop(true, 'screen-saver')
  // 全屏点击穿透（forward=true 让渲染层仍能收到 mousemove，用于判断指针是否在状态条上）
  computerOverlayWindow.setIgnoreMouseEvents(true, { forward: true })
  try {
    computerOverlayWindow.setVisibleOnAllWorkspaces(true)
  } catch {
    /* 平台不支持：忽略 */
  }
  computerOverlayWindow.loadFile(path.join(__dirname, 'computer-overlay.html'))
  computerOverlayWindow.once('ready-to-show', () => {
    if (!computerOverlayWindow || computerOverlayWindow.isDestroyed()) return
    computerOverlayWindow.showInactive()
  })
  computerOverlayWindow.on('closed', () => {
    computerOverlayWindow = null
    computerOverlayReady = false
  })
  const overlay = computerOverlayWindow
  overlay.webContents.on('crashed', () => {
    // 渲染层崩溃且仍有前台动作在执行：销毁重建，避免"正在操作"但看不见提示
    if (overlay === computerOverlayWindow) {
      computerOverlayWindow = null
      computerOverlayReady = false
      if (computerGuiSession.active) ensureComputerOverlay()
    }
  })
  return computerOverlayWindow
}

function destroyComputerOverlay() {
  computerOverlayReady = false
  lastComputerActivity = null
  if (!computerOverlayWindow || computerOverlayWindow.isDestroyed()) {
    computerOverlayWindow = null
    return
  }
  try {
    computerOverlayWindow.destroy()
  } catch {
    /* 忽略 */
  }
  computerOverlayWindow = null
}

/**
 * 结束 GUI 活动会话并让覆盖层消失。
 *
 * 触发点：空闲超时（操作做完了）、用户点状态条「停止」、策略被改为禁止、退出。
 */
function endComputerGuiSession(reason = 'idle') {
  if (computerGuiSession.idleTimer) {
    clearTimeout(computerGuiSession.idleTimer)
    computerGuiSession.idleTimer = null
  }
  const wasActive = computerGuiSession.active
  computerGuiSession.active = false
  computerGuiSession.lastActivityAt = 0
  destroyComputerOverlay()
  if (wasActive) {
    console.log(`[desktop] 前台 GUI 操作会话结束（${reason}）`)
    broadcastComputerForegroundState()
  }
}

/** 续期 GUI 会话：每个前台动作都会把空闲计时器往后推。 */
function touchComputerGuiSession() {
  computerGuiSession.lastActivityAt = Date.now()
  if (!computerGuiSession.active) {
    computerGuiSession.active = true
    ensureComputerOverlay()
    broadcastComputerForegroundState()
  }
  if (computerGuiSession.idleTimer) clearTimeout(computerGuiSession.idleTimer)
  computerGuiSession.idleTimer = setTimeout(() => {
    computerGuiSession.idleTimer = null
    endComputerGuiSession('idle')
  }, COMPUTER_GUI_IDLE_MS)
  if (typeof computerGuiSession.idleTimer.unref === 'function') {
    computerGuiSession.idleTimer.unref()
  }
}

/** 把一次动作轨迹推给覆盖层（未就绪时缓存，ready 后补发）。 */
function pushComputerActivity(payload) {
  const data = payload && typeof payload === 'object' ? payload : null
  if (!data) return
  lastComputerActivity = data
  if (!computerOverlayWindow || computerOverlayWindow.isDestroyed()) {
    ensureComputerOverlay()
  }
  if (!computerOverlayReady) return
  try {
    computerOverlayWindow.webContents.send('computer:activity', data)
  } catch {
    /* 忽略 */
  }
}

/**
 * bridge `/computer-activity`：computer worker 每执行一个**前台**动作上报一次。
 *
 * 后台 cua 动作不上报（它不移动真实鼠标，画假光标会误导）；
 * 每次上报都会创建/续期 GUI 会话，因此"操作完自动消失"由空闲计时器保证。
 */
function handleComputerActivity(payload) {
  if (computerForegroundMode !== 'auto') {
    return { ok: false, error: 'foreground_disabled' }
  }
  const data = payload && typeof payload === 'object' ? payload : {}
  // 只接受前台动作轨迹：避免 Agent 用 cua 后台操作时也弹状态条
  if (data.foreground === false) return { ok: true, skipped: true }
  touchComputerGuiSession()
  pushComputerActivity(data)
  return { ok: true, step: Number(data.step) || 0 }
}

/** bridge `/computer-foreground`：worker 执行前台动作前查询是否允许降级。 */
function handleComputerTakeoverQuery() {
  return {
    ok: true,
    // 语义：是否允许前台 GUI 降级（不是"用户是否开了常驻接管"）
    active: computerForegroundMode === 'auto',
    mode: computerForegroundMode,
    guiActive: Boolean(computerGuiSession.active),
  }
}

/** 设置前台策略（设置页开关）：从 auto 切到 off 时立即结束当前 GUI 会话。 */
function setComputerForegroundMode(mode) {
  const next = String(mode || '').trim() === 'off' ? 'off' : 'auto'
  computerForegroundMode = next
  if (next === 'off' && computerGuiSession.active) {
    endComputerGuiSession('policy-off')
  }
  broadcastComputerForegroundState()
  return computerForegroundSnapshot()
}

function createWidgetWindow() {
  if (widgetWindow && !widgetWindow.isDestroyed()) return
  const displays = screen.getAllDisplays()
  const position = sanitizeWidgetPosition(appModeState.widgetPosition, displays)
  // 首次启动（未选择形态）与未完成新手教程时必须展开：选择卡/教程需要面板空间，
  // 54px 的胶囊会把它们裁到窗口外（用户看到"空白窗口"）。
  const needsOnboarding = !appModeState.chosen || !appModeState.tutorialDone
  if (needsOnboarding) widgetExpanded = true
  const size = sanitizeWidgetSize(appModeState.widgetSize)
  widgetWindow = new BrowserWindow({
    x: position.x,
    y: position.y,
    width: widgetExpanded ? size.width : WIDGET.collapsedWidth,
    height: widgetExpanded ? size.height : WIDGET.collapsedHeight,
    minWidth: WIDGET.minWidth,
    minHeight: WIDGET.collapsedHeight,
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    // 展开态允许用户拉宽/拉高（记忆）；收起态锁定为胶囊
    resizable: widgetExpanded,
    movable: true,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    alwaysOnTop: appModeState.widgetPinned,
    // 透明窗口的系统阴影在 Windows 上按**矩形**绘制，会在圆角外露出四角黑边；
    // 阴影改由页面 CSS 提供（窗口内留白不足以承载时宁可不要阴影）。
    hasShadow: false,
    // Windows 11 默认给无边框窗口画**系统圆角**（约 8px），与本窗口页面的胶囊圆角
    // （≈半圆）弧度不一致：透明窗口里系统圆角/边框会在胶囊弧线外的四角露出直角暗边。
    // 关掉系统圆角，窗口形状完全交给页面 CSS（收起态胶囊、展开态圆角面板）。
    roundedCorners: false,
    show: false,
    title: '钰见我组件',
    icon: resolveAppIconPath(__dirname),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })
  // floating 层级：普通置顶之上但不抢全屏演示/游戏；取消置顶后窗口回到普通层级
  widgetWindow.setAlwaysOnTop(appModeState.widgetPinned, 'floating')
  if (typeof global.__attachDesktopContextMenu === 'function') {
    global.__attachDesktopContextMenu(widgetWindow)
  }

  const persistWidgetBounds = () => {
    if (!widgetWindow || widgetWindow.isDestroyed()) return
    const { x, y } = widgetWindow.getBounds()
    appModeState.widgetPosition = { x, y }
    if (widgetExpanded) {
      appModeState.widgetSize = sanitizeWidgetSize(widgetWindow.getBounds())
    }
    persistAppMode()
  }
  const schedulePersistBounds = () => {
    if (widgetMoveTimer) clearTimeout(widgetMoveTimer)
    widgetMoveTimer = setTimeout(() => {
      widgetMoveTimer = null
      persistWidgetBounds()
    }, 300)
  }
  // 悬停 peek（状态栏临时加高）期间拖动窗口时同步锚点：否则 mouseleave 触发
  // setWidgetStatusPeek(0) 会按**旧锚点**把窗口拉回原处，用户看到的就是
  // 「拖了又弹回上一个位置」（2026-11-22 实测反馈）。这里改成跟随当前 y。
  widgetWindow.on('move', () => {
    if (widgetStatusPeek > 0 && widgetWindow && !widgetWindow.isDestroyed()) {
      widgetStatusPeekAnchorY = widgetWindow.getBounds().y
    }
    schedulePersistBounds()
  })
  widgetWindow.on('resize', schedulePersistBounds)
  // **关键：组件窗口必须与主窗口一样「关闭 = 隐藏」**（2026-12-03 用户实测反馈）。
  //
  // 组件窗口 frame:false / minimizable:false / skipTaskbar:true —— 用户既没有最小化
  // 按钮，任务栏里也找不到它，唯一的进出通道就是托盘。若这里不拦 close：
  //   ① 任何路径触发 close（Esc、误触、系统快捷键）都会真销毁窗口；
  //   ② 下次 createWidgetWindow() 重新 loadURL → 整个 Vue 应用重新初始化，
  //      正在输入的草稿（内存态）、当前打开的会话、组件内展开的 tab 全部回到初始值。
  // 用户看到的现象就是「从托盘双击重新展开，内容全部清空」。
  // 拦成 hide 后与主窗口语义一致：窗口保活，渲染层内存状态原样保留。
  widgetWindow.on('close', (event) => {
    if (!isQuitting) {
      event.preventDefault()
      persistWidgetBounds()
      widgetWindow.hide()
    }
  })
  widgetWindow.on('closed', () => {
    widgetWindow = null
  })

  const devUrl = process.env.VITE_DEV_SERVER_URL
  if (devUrl) {
    widgetWindow.loadURL(`${devUrl.replace(/\/$/, '')}#/widget`)
  } else {
    widgetWindow.loadFile(resolveUiIndex(), { hash: '/widget' })
  }
  widgetWindow.on('ready-to-show', () => {
    if (appModeState.mode === 'widget') widgetWindow.show()
  })
}

/** 切到完整面板时打开指定路由（组件内点会话/新对话用；切换与导航必须原子）。 */
function openInFullPanel(target) {
  switchAppMode('full')
  if (!mainWindow || mainWindow.isDestroyed()) return
  const payload = typeof target === 'string' ? { path: target } : target || { path: '/home' }
  const send = () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('app:navigate', payload)
    }
  }
  if (mainWindow.webContents.isLoading()) {
    mainWindow.webContents.once('did-finish-load', send)
  } else {
    send()
  }
}

/**
 * 组件窗口置顶开关（组件右下角铆钉）。
 *
 * 主进程是唯一权威：状态写 app-mode.json（`widgetPinned`），窗口存在时同步
 * `setAlwaysOnTop`，并通过 `app:mode-changed` 广播给渲染层。窗口尚未创建时只持久化，
 * 下次 `createWidgetWindow()` 按状态决定初始层级。
 */
function setWidgetPinned(pinned) {
  appModeState = { ...appModeState, widgetPinned: Boolean(pinned) }
  if (widgetWindow && !widgetWindow.isDestroyed()) {
    // floating 层级：普通置顶之上但不抢全屏演示/游戏；false 时回到普通窗口层级
    widgetWindow.setAlwaysOnTop(appModeState.widgetPinned, 'floating')
  }
  persistAppMode()
  broadcastAppMode()
  return appModeState.widgetPinned
}

/**
 * 设置组件背景填充不透明度（2026-12-03「我的→外观」滑条）。
 *
 * 调的是**背景填充的浓淡**，不是整体透明度：渲染层把该值注入 CSS 变量，
 * 只影响 `.wv-root` / `.wv-head` 背景层的 alpha；文字、图标、边框、内高光
 * 全部不受影响。所以拉到 0 得到的是一块纯毛玻璃——仍可读、仍可操作，
 * 不会出现「整个组件虚化」的观感（第一版就是错在用了 CSS opacity）。
 *
 * 主进程只负责钳位、落盘与广播（单一权威），不做绘制。
 */
function setWidgetBackground(value) {
  const next = sanitizeWidgetBackground(Number(value))
  appModeState = { ...appModeState, widgetBackground: next }
  persistAppMode()
  broadcastAppMode()
  return next
}

/** 展开/收起组件窗口（宽度不变，高度在胶囊与面板之间切换）。 */
function setWidgetExpanded(expanded) {
  widgetExpanded = expanded === true
  // 展开态随 appMode 落盘：应用重启/渲染进程重建后回到用户上次的形态
  appModeState = { ...appModeState, widgetExpanded }
  persistAppMode()
  // 展开/收起都回到基准高度：peek 只是收起态悬停的临时加高。
  widgetStatusPeek = 0
  widgetStatusPeekAnchorY = null
  if (!widgetWindow || widgetWindow.isDestroyed()) return widgetExpanded
  const current = widgetWindow.getBounds()
  const size = widgetExpanded
    ? sanitizeWidgetSize(appModeState.widgetSize)
    : { width: WIDGET.collapsedWidth, height: WIDGET.collapsedHeight }
  const displays = screen.getAllDisplays()
  // 展开后可能超出屏幕底部：按所在显示器的 workArea 上移，避免面板跑到屏幕外
  const display =
    screen.getDisplayMatching({
      x: current.x,
      y: current.y,
      width: size.width,
      height: size.height,
    }) || screen.getPrimaryDisplay()
  const area = display.workArea
  const y = Math.max(area.y, Math.min(current.y, area.y + area.height - size.height))
  widgetWindow.setResizable(widgetExpanded)
  widgetWindow.setBounds({ x: current.x, y, width: size.width, height: size.height })
  broadcastAppMode()
  return widgetExpanded
}

/** 收起态状态栏悬停：临时加高窗口显示任务列表（不改展开态/尺寸记忆）。 */
function setWidgetStatusPeek(height) {
  // 展开态尺寸由 setWidgetExpanded 唯一管理：这里再 setBounds 会把面板压回胶囊高度
  // （历史 bug：点头像展开的同一帧里 closeProfilePeek 触发 peek(0)，面板闪现后被压扁）。
  if (widgetExpanded) {
    widgetStatusPeek = 0
    widgetStatusPeekAnchorY = null
    return 0
  }
  const next = sanitizeStatusPeek(height)
  if (!widgetWindow || widgetWindow.isDestroyed()) {
    widgetStatusPeek = next
    return widgetStatusPeek
  }
  const current = widgetWindow.getBounds()
  if (next > 0 && widgetStatusPeek === 0) widgetStatusPeekAnchorY = current.y
  widgetStatusPeek = next
  const targetHeight = WIDGET.collapsedHeight + next
  const display = screen.getDisplayMatching(current) || screen.getPrimaryDisplay()
  const area = display.workArea
  // 以悬停前的 y 为锚点：靠近屏幕底部时临时上移，收起后回到原位。
  const anchorY = widgetStatusPeekAnchorY ?? current.y
  const y = Math.max(area.y, Math.min(anchorY, area.y + area.height - targetHeight))
  widgetWindow.setBounds({
    x: current.x,
    y,
    width: WIDGET.collapsedWidth,
    height: targetHeight,
  })
  if (next === 0) widgetStatusPeekAnchorY = null
  return widgetStatusPeek
}

/**
 * 形态切换的**唯一实现**（渲染进程/托盘都调它）：显示目标窗口 + 隐藏另一个。
 * 禁止在别处各自 hide/show，否则会出现两个窗口同时可见。
 */
function switchAppMode(nextMode) {
  const mode = normalizeMode(nextMode, appModeState.mode)
  appModeState = { ...appModeState, mode, chosen: true }
  persistAppMode()
  if (mode === 'widget') {
    if (mainWindow && !mainWindow.isDestroyed()) mainWindow.hide()
    createWidgetWindow()
    // 灵动岛默认收起；首次选择/教程未完成时保持展开（否则引导被裁掉）
    setWidgetExpanded(!appModeState.chosen || !appModeState.tutorialDone)
    if (widgetWindow && !widgetWindow.isDestroyed()) {
      widgetWindow.show()
      widgetWindow.focus()
    }
  } else {
    if (widgetWindow && !widgetWindow.isDestroyed()) widgetWindow.hide()
    showMainWindow()
  }
  broadcastAppMode()
  return mode
}

/** 托盘「重新播放新手教程」：回到组件并让组件窗口重新走 4 步。 */
function replayAppTutorial() {
  appModeState = { ...appModeState, tutorialDone: false }
  persistAppMode()
  switchAppMode('widget')
  setWidgetExpanded(true)
  if (!widgetWindow || widgetWindow.isDestroyed()) return
  const send = () => {
    if (widgetWindow && !widgetWindow.isDestroyed()) {
      widgetWindow.webContents.send('app:replay-tutorial')
    }
  }
  if (widgetWindow.webContents.isLoading()) {
    widgetWindow.webContents.once('did-finish-load', send)
  } else {
    send()
  }
}

function workerStatusSnapshot() {
  const result = {}
  for (const [name, child] of workers.entries()) {
    result[name] = Boolean(child && !child.killed)
  }
  return result
}

// 为 worker 探测一个空闲端口：优先使用 preferred，被占用则向上顺延。
// 桌面端与 Docker 容器可能同用 8765-8767（docker-compose 映射），
// 顺延可避免绑定失败（WinError 10013）导致 worker 异常退出。
// exclude 用于串行分配时跳过已被其它 worker 拿到的端口，避免撞端口。
async function probePort(preferred, maxAttempts = 50, exclude = new Set()) {
  for (let offset = 0; offset < maxAttempts; offset += 1) {
    const candidate = preferred + offset
    if (exclude.has(candidate)) continue
    try {
      const server = net.createServer()
      const ok = await new Promise((resolve) => {
        server.once('error', () => resolve(false))
        server.listen(candidate, '127.0.0.1', () => {
          server.close(() => resolve(true))
        })
      })
      if (ok) return candidate
    } catch {
      // 继续尝试下一个
    }
  }
  return preferred
}

function workerCommand(name) {
  const resourcesDir = process.resourcesPath || ''
  const bundledCandidates = [
    path.join(resourcesDir, 'yujianwo-worker', 'yujianwo-worker.exe'),
    path.join(resourcesDir, 'yujianwo-worker.exe'),
  ]
  for (const exePath of bundledCandidates) {
    if (exePath && fs.existsSync(exePath)) {
      return { cmd: exePath, args: [name] }
    }
  }
  const script = workerScript()
  if (script && fs.existsSync(script)) {
    return { cmd: pythonBin(), args: [script, name] }
  }
  return null
}

function startWorker(name, env) {
  const command = workerCommand(name)
  if (!command) {
    console.warn(`[desktop] worker 命令不可用: ${name}（无打包 exe，脚本 ${workerScript(name)} 也不存在）`)
    return
  }
  const child = spawn(command.cmd, command.args, {
    env: {
      ...process.env,
      ...env,
      // 宿主存活看门狗：worker 周期性检测 Electron 主进程 PID，
      // 主进程退出（正常/被杀/崩溃）即自杀，避免进程树残留。
      // 同时传宿主可执行文件路径：Windows 会复用 PID，只认 PID 会把「别人」
      // 当成宿主继续活着（2026-10-13 实测：宿主被杀后 3 个 worker 变孤儿并占住端口）。
      YUJIANWO_HOST_PID: String(process.pid),
      YUJIANWO_HOST_EXE: process.execPath,
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  child.stdout.on('data', (chunk) => console.log(`[${name}] ${String(chunk).trim()}`))
  child.stderr.on('data', (chunk) => console.error(`[${name}] ${String(chunk).trim()}`))
  child.on('error', (err) => {
    console.error(`[desktop] ${name} worker spawn failed: ${err.message}`)
    workers.delete(name)
  })
  child.on('exit', (code) => {
    console.log(`[desktop] ${name} worker exited: ${code}`)
    workers.delete(name)
    // 唤醒监听自愈（体验优先）：用户开着唤醒词时，worker 异常退出意味着
    // 「开关亮着但喊了没反应」——这是最差的体感。自动重启，5 分钟内最多 3 次，
    // 超限说明配置/依赖有问题，交给设置页的「未就绪」原因，不再空转。
    if (name === 'wake' && !isQuitting && appModeState.wakeEnabled) {
      const now = Date.now()
      wakeRestartAttempts = wakeRestartAttempts.filter((t) => now - t < 5 * 60 * 1000)
      if (wakeRestartAttempts.length < 3) {
        wakeRestartAttempts.push(now)
        if (wakeRestartTimer) clearTimeout(wakeRestartTimer)
        wakeRestartTimer = setTimeout(() => {
          wakeRestartTimer = null
          if (!isQuitting && appModeState.wakeEnabled) {
            console.warn('[desktop] 唤醒监听异常退出，自动重启')
            startWakeWordWorker(true)
          }
        }, 3000)
        return
      }
    }
    if (!isQuitting) {
      // 异常退出最常见的原因是**端口被残留进程占用**（上一次运行留下的孤儿
      // worker 会继续占着 8765-8768）：此时桥仍会把请求转发到那个旧 worker，
      // 而旧 worker 持有上一轮的随机 token ⇒ 本机能力全部 401，界面却看不出异常。
      // 因此这里必须给出可操作的处置，而不是笼统的「功能可能不可用」。
      notify(
        `${name} worker 已退出`,
        code
          ? `异常退出（code ${code}）。若本机文件/终端/浏览器能力一直不可用，` +
            `通常是残留进程占用了端口——请关闭所有桌面端窗口后重新打开一个。`
          : '已停止运行',
      )
    }
  })
  workers.set(name, child)
  console.log(`[desktop] started ${name} worker (cmd=${command.cmd} pid=${child.pid})`)
}

function stopWorker(name) {
  const child = workers.get(name)
  if (!child) return
  workers.delete(name)
  // Windows 下 worker 为 PyInstaller onefile：spawn 出来的是引导进程，
  // 它会再派生真正的服务进程。child.kill() 只杀引导进程，服务进程会变孤儿
  // 残留并继续占用端口 → 用 taskkill /T 杀整棵进程树。
  if (process.platform === 'win32' && child.pid) {
    try {
      execSync(`taskkill /PID ${child.pid} /T /F`, { stdio: 'ignore' })
      return
    } catch {
      // taskkill 失败（进程已退出等）时回退 child.kill()
    }
  }
  child.kill()
}

async function callLocalWorker(baseUrl, token, payload) {
  const response = await fetch(`${baseUrl}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(payload),
  })
  return response.json()
}

// ── 平台登录态采集（扫码登录窗口） ────────────────────────────────────────────
//
// 为什么由桌面端做：数据中心 IP + headless 浏览器是平台风控高危特征；本机是真实 IP +
// 真实 Chromium，且 Electron 的 `persist:` 分区天然持久化登录态（重启后仍可复用）。
// 采集到的 storage_state 加密上报服务端（/platform-sessions），后续「读自己作品 / 半自动发布」
// 都在本机带登录态执行。判定与构造逻辑在 platform-login.js（纯函数，node --test 覆盖）。
let platformLoginWindow = null
// 二维码镜像刷新间隔：平台二维码通常 1~2 分钟过期，20s 一刷既能跟上轮换又不刷屏
const PLATFORM_QR_REFRESH_INTERVAL_MS = 20_000

async function fetchPlatformCatalog() {
  const accessToken = credentialStore ? credentialStore.load() : null
  const cfg = syncConfig()
  const apiBase = cfg && cfg.apiBase
  if (!accessToken || !apiBase) return null
  try {
    const resp = await fetch(`${apiBase}/platform-sessions`, {
      headers: { Authorization: `Bearer ${accessToken}`, 'X-Client-Type': 'desktop' },
    })
    if (!resp.ok) return null
    const json = await resp.json().catch(() => null)
    return (json && json.data) || null
  } catch (err) {
    console.warn(`[desktop] 读取平台目录失败: ${err && err.message ? err.message : err}`)
    return null
  }
}

async function uploadPlatformSession(platform, storageState) {
  const accessToken = credentialStore ? credentialStore.load() : null
  const cfg = syncConfig()
  const apiBase = cfg && cfg.apiBase
  if (!accessToken || !apiBase) {
    return { ok: false, reason: 'no_credential' }
  }
  try {
    const resp = await fetch(`${apiBase}/platform-sessions`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${accessToken}`,
        'X-Client-Type': 'desktop',
      },
      body: JSON.stringify({
        platform,
        storage_state: storageState,
        device_id: bridgeAccessInfo ? bridgeAccessInfo.deviceId : '',
      }),
    })
    const json = await resp.json().catch(() => null)
    if (!resp.ok || !json || json.code !== 'success') {
      return { ok: false, reason: (json && json.message) || `http_${resp.status}` }
    }
    return { ok: true, data: json.data }
  } catch (err) {
    return { ok: false, reason: err && err.message ? err.message : 'network_error' }
  }
}

/**
 * 打开平台登录窗口：用户扫码 → 轮询检测关键 cookie → 采集 storage_state → 上报 → 关窗。
 *
 * 返回 {ok, platform, logged_in, reason}；窗口被用户手动关闭视为取消（reason=window_closed）。
 */
async function openPlatformLoginWindow(platformKey, { wait = true } = {}) {
  const key = String(platformKey || '').trim().toLowerCase()
  if (!key) return { ok: false, reason: 'platform_required' }
  if (platformLoginWindow && !platformLoginWindow.isDestroyed()) {
    platformLoginWindow.focus()
    return { ok: false, reason: 'already_open' }
  }
  const catalog = await fetchPlatformCatalog()
  const spec = catalog && (catalog.platforms || []).find((item) => item.key === key)
  if (!spec) {
    return { ok: false, reason: 'unknown_platform' }
  }

  const partition = resolvePlatformPartition(key)
  const win = new BrowserWindow({
    ...buildLoginWindowOptions(spec.name),
    parent: mainWindow || undefined,
    autoHideMenuBar: true,
    webPreferences: {
      partition,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })
  platformLoginWindow = win

  let settled = false
  let pollTimer = null
  const broadcastLoginResult = (payload) => {
    // 登录终态推送（与 desktop:update-status 同款模式）：轮询只能看到「还没登录」，
    // 关闭窗口这个终态必须主动告知，否则卡片会一直转圈。
    for (const win of BrowserWindow.getAllWindows()) {
      if (!win.isDestroyed()) win.webContents.send('platform:login-result', payload)
    }
  }
  const finish = (result) => {
    if (settled) return
    settled = true
    if (pollTimer) clearInterval(pollTimer)
    broadcastLoginResult(result)
    if (platformLoginWindow && !platformLoginWindow.isDestroyed()) {
      platformLoginWindow.close()
    }
    platformLoginWindow = null
    return result
  }

  let qrTimer = null
  const stopQrLoop = () => {
    if (qrTimer) clearInterval(qrTimer)
    qrTimer = null
    void uploadPlatformQr(key, '') // 窗口结束即清二维码（一次性临时图）
  }

  // wait=false：窗口在后台继续跑，调用方（对话内动作卡）改为轮询登录态与二维码。
  // 为什么需要：阻塞到窗口关闭的返回值让「卡片里显示二维码」永远来不及——用户扫码期间
  // 卡片拿不到任何信息；打开即返回 + 轮询才能让二维码在对话里实时可见。
  const loginPromise = new Promise((resolve) => {
    win.on('closed', () => {
      stopQrLoop()
      resolve(finish({ ok: false, platform: key, logged_in: false, reason: 'window_closed' }))
    })

    // 登录成功的**实证校验**：用同一登录态打开作品页，确认不再被 302 到登录页。
    // 那正是后续真正要用的能力——验过才算成功，避免「显示已登录但读不到作品」。
    //
    // 超时兜底（2026-12-10）：`webContents.loadURL` 在平台返回风控页/长连接时不保证
    // 触发 did-finish-load，会让整个登录窗口永久挂住（实测：小红书「安全验证」页
    // 下窗口 60s+ 不结束）。每个候选页只给 10s，超时按「该页不可用」继续下一个。
    const PROBE_PAGE_TIMEOUT_MS = 10_000
    const withTimeout = (promise, ms, label) =>
      Promise.race([
        promise,
        new Promise((resolve, reject) =>
          setTimeout(() => reject(new Error(`${label} 超时 ${ms}ms`)), ms),
        ),
      ])
    const verifyLoggedIn = async () => {
      const worksUrls = resolveWorksUrls(key)
      if (worksUrls.length === 0) return true
      // 2026-12-10 修：**逐个候选页尝试，任一可访问即算登录成功**。
      // 此前只验 worksUrls[0]，而小红书当时的第一个候选是创作者中心
      // (`creator.xiaohongshu.com`)——扫码登录给的是主站会话，创作者中心需单独
      // 授权 → 校验永远失败 → 状态一直 expired，用户「扫了码却显示未登录」。
      for (const worksUrl of worksUrls) {
        const probe = new BrowserWindow({
          show: false,
          webPreferences: { partition, contextIsolation: true, nodeIntegration: false, sandbox: true },
        })
        try {
          await withTimeout(probe.loadURL(worksUrl), PROBE_PAGE_TIMEOUT_MS, '校验页加载')
          await new Promise((resolve) => setTimeout(resolve, 2500))
          const raw = await probe.webContents.executeJavaScript(buildLoginStateScript(), true)
          const state = JSON.parse(raw || '{}')
          // 判定方向必须与函数语义一致（2026-12-10 修 **反向判定 bug**）：此前写成
          // `if (!isLoginStateResolved(state)) return true`——作品页**正常**（已登录）
          // 时 `isLoginStateResolved=true` 不返回，遍历完两个候选后反倒 return false，
          // 于是「扫码成功、cookie 有效、创作中心能看到作品」的用户被判成未登录，
          // 配合没有总超时 → 登录窗口永远转圈（实测 3 分钟不结束）。
          // 正确语义：作品页可正常渲染（非登录页、非风控页、无登录表单）= 登录态对该域有效。
          if (isLoginStateResolved(state)) {
            return true
          }
        } catch (err) {
          console.warn(
            `[desktop] 登录校验页失败（继续试下一个）url=${worksUrl}: ${err && err.message}`,
          )
        } finally {
          if (!probe.isDestroyed()) probe.destroy()
        }
      }
      return false
    }

    let resolvedStreak = 0
    // 总超时（2026-12-10）：`DEFAULT_LOGIN_TIMEOUT_MS` 此前只定义未使用，窗口能无限
    // 挂住。风控页下用户可能在窗口里过验证码，给足 5 分钟；到点必须收敛为失败终态
    // 并关窗，否则前端卡片一直转圈、用户不知道该干什么。
    const loginDeadline = Date.now() + DEFAULT_LOGIN_TIMEOUT_MS
    // verify 冷却（2026-12-10）：verify 会新开窗口访问作品页，2s 一轮反复 probe 正是
    // 触发平台风控的原因（实测小红书跳 captcha）。失败后 15s 内不再 probe。
    let verifyBlockedUntil = 0
    const poll = async () => {
      if (settled || win.isDestroyed()) return
      if (Date.now() > loginDeadline) {
        resolve(
          finish({
            ok: false,
            platform: key,
            logged_in: false,
            reason: 'timeout',
            message: '登录超时：若页面要求安全验证，请在窗口中完成验证后重试',
          }),
        )
        return
      }
      try {
        // 判据：页面是否仍在登录页（URL 层）——**不看 cookie**（实测未登录也有 web_session）
        const rawState = await win.webContents.executeJavaScript(buildLoginStateScript(), true)
        const state = JSON.parse(rawState || '{}')
        if (!isLoginStateResolved(state)) {
          resolvedStreak = 0
          return
        }
        resolvedStreak += 1
        // 连续两次离开登录页再校验，避开扫码后的瞬时跳转
        if (resolvedStreak < 2) return
        if (Date.now() < verifyBlockedUntil) return
        if (!(await verifyLoggedIn())) {
          resolvedStreak = 0
          verifyBlockedUntil = Date.now() + 15_000
          return
        }
        const all = await win.webContents.session.cookies.get({})
        const scoped = filterPlatformCookies(all, spec.cookie_domains)
        let localStorageEntries = []
        try {
          const raw = await win.webContents.executeJavaScript(
            `(() => { try { return JSON.stringify([[location.origin, Object.entries(localStorage)]]); } catch (e) { return '[]'; } })()`,
            true,
          )
          localStorageEntries = (JSON.parse(raw || '[]') || []).map(([origin, items]) => ({
            origin,
            items,
          }))
        } catch (err) {
          // localStorage 读不到不阻断：cookie 已足够支撑「读自己作品」，如实记录
          console.warn(`[desktop] 读取 ${key} localStorage 失败（忽略）: ${err && err.message}`)
        }
        const storageState = buildStorageState(scoped, localStorageEntries)
        const uploaded = await uploadPlatformSession(key, storageState)
        if (!uploaded.ok) {
          resolve(
            finish({
              ok: false,
              platform: key,
              logged_in: true,
              reason: uploaded.reason || 'upload_failed',
            }),
          )
          return
        }
        stopQrLoop()
        resolve(finish({ ok: true, platform: key, logged_in: true, session: uploaded.data }))
      } catch (err) {
        console.warn(`[desktop] 平台登录轮询失败: ${err && err.message ? err.message : err}`)
      }
    }

    // 登录页本身也可能挂住（风控页/长连接不触发 did-finish-load）：15s 内没完成就
    // 明确失败，不让窗口停在空白页。
    withTimeout(win.loadURL(spec.login_url), 15_000, '登录页加载').catch((err) => {
      console.warn(`[desktop] 打开 ${key} 登录页失败: ${err && err.message}`)
      resolve(finish({ ok: false, platform: key, logged_in: false, reason: 'load_failed' }))
    })
    pollTimer = setInterval(() => void poll(), PLATFORM_LOGIN_POLL_INTERVAL_MS)
    if (typeof pollTimer.unref === 'function') pollTimer.unref()

    // 二维码镜像：页面加载后先等一拍再采（二维码要等页面渲染出来），之后周期刷新
    setTimeout(() => {
      if (!win.isDestroyed()) void captureAndUploadQr(win, key)
    }, 1500)
    qrTimer = setInterval(() => {
      if (!win.isDestroyed()) void captureAndUploadQr(win, key)
    }, PLATFORM_QR_REFRESH_INTERVAL_MS)
    if (typeof qrTimer.unref === 'function') qrTimer.unref()
  })
  if (!wait) {
    // 立即返回：窗口与二维码采集在后台继续；登录完成/关闭由轮询方感知
    void loginPromise
    return { ok: true, platform: key, opened: true }
  }
  return await loginPromise
}

/**
 * 平台页面抓取（**带登录态分区**在用户电脑上执行）。
 *
 * 服务端经 bridge `/platform` 调用（见 bridge.js 的进程内 handler 支持）；返回**原始信号**
 * （链接/标题/页面文本/SSR 状态），由服务端解析——客户端是编译产物，页面结构一变就要发包，
 * 把解析留在服务端可以随改随生效。
 *
 * 为什么用 Electron 自带窗口而不是本机 Playwright：① 登录态就在 `persist:` 分区里，直接复用，
 * 不必把 cookie 往返传递；② 打包版 worker 不含 Playwright，这样零额外依赖。
 */
/**
 * 本地知识库文件操作（服务端经 bridge `/localfile` 调用）。
 *
 * 用途：**本地库**（storage_location=local）的文件只存在于用户电脑上，服务端：
 * - 需要「产物放哪」时取根目录（`op=root`，桌面端创建并返回，服务端据此传给渲染 worker）；
 * - 需要解析/预览时按需读取字节（`op=read`，见后续）；
 * - 删除时移入本机回收站（`op=delete`）。
 *
 * 安全边界：根目录固定在用户「文档」下（用户可见、可自行整理），且**只允许该根目录内**
 * 的路径——服务端登记的本机路径都来自这里，越界请求一律拒绝（防被当成任意文件读取）。
 */
/**
 * 发布草稿到平台（**用户电脑上执行**，默认半自动）。
 *
 * 流程：打开发布页（登录态来自 persist 分区）→ 把**本机成片**塞进上传输入框
 * （文件就在本机，无需下载）→ 填标题/正文（话题以 `#话题` 追加）→
 * **默认停在发布按钮前**（`auto_submit=true` 才点）。返回截图供对话内确认。
 *
 * 为什么默认不点：平台对自动化发布有限制，账号风险应由用户决定（半自动是既定产品语义）。
 */
async function publishToPlatform(payload) {
  const platform = String((payload && payload.platform) || '').trim().toLowerCase()
  const config = resolvePublishConfig(platform)
  if (!config) return { ok: false, error: `unsupported_platform:${platform}` }

  const localPath = String((payload && payload.local_path) || '').trim()
  if (!localPath) {
    return { ok: false, error: 'draft_without_local_file: 该草稿没有本机成片路径，无法上传' }
  }
  try {
    if (!fs.existsSync(localPath)) {
      return { ok: false, error: `本机成片不存在（可能已被移动或删除）：${localPath}` }
    }
  } catch (err) {
    return { ok: false, error: `检查本机成片失败：${err && err.message}` }
  }

  const partition = resolvePlatformPartition(platform)
  const win = new BrowserWindow({
    show: true, // 发布要用户看得见（半自动：他要在页面上确认后点发布）
    width: 1280,
    height: 900,
    title: `${platform} 发布`,
    webPreferences: { partition, contextIsolation: true, nodeIntegration: false, sandbox: true },
  })
  try {
    await win.loadURL(config.publishUrl)
    await new Promise((resolve) => setTimeout(resolve, 3500))

    const stateRaw = await win.webContents.executeJavaScript(buildLoginStateScript(), true)
    const state = JSON.parse(stateRaw || '{}')
    if (String(state.url || '').includes('/login')) {
      return { ok: false, error: 'login_required', attempts: [{ url: state.url }] }
    }

    // 1) 上传成片（文件在本机 → 直接 setInputFiles）
    let uploaded = false
    for (const selector of config.fileInputSelectors) {
      try {
        // Electron 没有 setInputFiles API → 走 CDP 的 DOM.setFileInputFiles（原生支持本机路径）
        if (!win.webContents.debugger.isAttached()) win.webContents.debugger.attach('1.3')
        const doc = await win.webContents.debugger.sendCommand('DOM.getDocument')
        const node = await win.webContents.debugger.sendCommand('DOM.querySelector', {
          nodeId: doc.root.nodeId,
          selector,
        })
        if (node && node.nodeId) {
          await win.webContents.debugger.sendCommand('DOM.setFileInputFiles', {
            nodeId: node.nodeId,
            files: [localPath],
          })
          uploaded = true
          break
        }
      } catch (err) {
        console.warn(`[desktop] 上传成片失败（选择器 ${selector}）: ${err && err.message}`)
      }
    }
    if (!uploaded) {
      return {
        ok: false,
        error: 'upload_failed: 没能把成片塞进上传框（发布页结构可能已变化，需要更新选择器）',
      }
    }
    // 等平台处理上传（大文件较慢，给足时间；失败会被下面的填写步骤暴露）
    await new Promise((resolve) => setTimeout(resolve, 12000))

    // 2) 填标题 / 正文（正文追加话题）
    const caption = buildCaptionWithTopics(payload && payload.caption, payload && payload.topics)
    const fillScript = `(() => {
      const out = { title: false, caption: false };
      const setValue = (el, value) => {
        if (!el) return false;
        el.focus();
        if (el.isContentEditable) { el.innerText = value; }
        else { el.value = value; }
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        return true;
      };
      for (const sel of ${JSON.stringify(config.titleSelectors)}) {
        const el = document.querySelector(sel);
        if (el) { out.title = setValue(el, ${JSON.stringify(String((payload && payload.title) || ''))}); break; }
      }
      for (const sel of ${JSON.stringify(config.captionSelectors)}) {
        const el = document.querySelector(sel);
        if (el) { out.caption = setValue(el, ${JSON.stringify(caption)}); break; }
      }
      return JSON.stringify(out);
    })()`
    const filled = JSON.parse((await win.webContents.executeJavaScript(fillScript, true)) || '{}')
    await new Promise((resolve) => setTimeout(resolve, 1500))

    // 3) 默认**不点发布**；auto_submit 才点
    let submitted = false
    if (payload && payload.auto_submit) {
      const clickScript = `(() => {
        for (const sel of ${JSON.stringify(config.submitSelectors)}) {
          const el = document.querySelector(sel);
          if (el) { el.click(); return true; }
        }
        return false;
      })()`
      submitted = Boolean(await win.webContents.executeJavaScript(clickScript, true))
      if (submitted) await new Promise((resolve) => setTimeout(resolve, 4000))
    }

    let screenshot = ''
    try {
      const image = await win.webContents.capturePage()
      screenshot = image.toPNG().toString('base64')
    } catch (err) {
      console.warn(`[desktop] 发布页截图失败（忽略）: ${err && err.message}`)
    }

    const described = describePublishResult({
      submitted,
      url: win.webContents.getURL(),
      autoSubmit: Boolean(payload && payload.auto_submit),
    })
    return {
      ok: true,
      ...described,
      filled,
      uploaded: true,
      screenshot_base64: screenshot,
      // 发布窗口保持打开：半自动时用户要在页面上点发布；用户自行关闭
    }
  } catch (err) {
    if (!win.isDestroyed()) win.destroy()
    return { ok: false, error: `发布流程失败：${err && err.message}` }
  }
}

async function handleLocalFileRequest(payload) {
  const op = String((payload && payload.op) || '').trim().toLowerCase()
  const defaultRoot = resolveLocalKbRoot(app.getPath('documents'))
  if (!defaultRoot) return { ok: false, error: 'documents_dir_unavailable' }
  // 本机库可指定自定义存储目录（knowledge_base.local_root，2026-10-17）：
  // payload.root 优先——越界校验与读写都以它为根；缺省用桌面端默认目录
  const customRoot = String((payload && payload.root) || '').trim()
  const root = customRoot || defaultRoot

  if (op === 'root') {
    try {
      fs.mkdirSync(defaultRoot, { recursive: true })
    } catch (err) {
      return { ok: false, error: `创建本地库目录失败：${err && err.message}` }
    }
    return { ok: true, root: defaultRoot, device_id: resolveDesktopDeviceId() }
  }

  const targetPath = String((payload && payload.path) || '').trim()
  if (op === 'list') {
    return localFileService.listEntries(root, targetPath || root)
  }
  if (!targetPath) return { ok: false, error: 'path_required' }
  if (op === 'stat') {
    return localFileService.statPath(root, targetPath)
  }
  const normalizedRoot = path.resolve(root)
  const normalizedTarget = path.resolve(targetPath)
  const insideRoot =
    normalizedTarget === normalizedRoot ||
    normalizedTarget.startsWith(normalizedRoot + path.sep)
  if (!insideRoot) {
    // 越界：本地库只允许访问统一根目录内的文件（服务端登记的路径都来自这里）
    return { ok: false, error: 'path_outside_local_kb_root' }
  }

  if (op === 'read') {
    try {
      const stat = fs.statSync(normalizedTarget)
      if (!stat.isFile()) return { ok: false, error: 'not_a_file' }
      const content = fs.readFileSync(normalizedTarget)
      return {
        ok: true,
        path: normalizedTarget,
        size_bytes: content.length,
        content_base64: content.toString('base64'),
      }
    } catch (err) {
      return { ok: false, error: `读取失败：${err && err.message}` }
    }
  }

  /**
   * 分段读取（2026-12-04 大附件支持）。
   *
   * 为什么需要：`op=read` 把整个文件读进内存再 base64，几 G 的视频/PPT
   * 会直接把主进程内存打爆（base64 膨胀 4/3，再叠加 JSON 序列化）。
   * 分段读让调用方按块拉取并落盘，峰值内存只与块大小有关。
   *
   * 语义与 `read` 完全一致（同样受 root 越界校验约束），只是多了 offset/length。
   */
  if (op === 'read_chunk') {
    try {
      const stat = fs.statSync(normalizedTarget)
      if (!stat.isFile()) return { ok: false, error: 'not_a_file' }
      const offset = Math.max(0, Number(payload && payload.offset) || 0)
      // 单块上限 8MB：足够大以减少往返次数，又不至于占满内存
      const length = Math.min(
        Math.max(1, Number(payload && payload.length) || 8 * 1024 * 1024),
        8 * 1024 * 1024,
      )
      if (offset > stat.size) {
        return { ok: false, error: 'offset_out_of_range' }
      }
      const actualLength = Math.min(length, Math.max(0, stat.size - offset))
      const buffer = Buffer.alloc(actualLength)
      const fd = fs.openSync(normalizedTarget, 'r')
      let bytesRead = 0
      try {
        bytesRead = fs.readSync(fd, buffer, 0, actualLength, offset)
      } finally {
        fs.closeSync(fd)
      }
      return {
        ok: true,
        path: normalizedTarget,
        size_bytes: stat.size,
        offset,
        chunk_bytes: bytesRead,
        eof: offset + bytesRead >= stat.size,
        content_base64: buffer.subarray(0, bytesRead).toString('base64'),
      }
    } catch (err) {
      return { ok: false, error: `分段读取失败：${err && err.message}` }
    }
  }

  if (op === 'delete') {
    // 移入本机回收站而非物理删除：与 os 工具同语义，用户可恢复
    try {
      if (!fs.existsSync(normalizedTarget)) return { ok: true, removed: false }
      await shell.trashItem(normalizedTarget)
      return { ok: true, removed: true }
    } catch (err) {
      return { ok: false, error: `移入回收站失败：${err && err.message}` }
    }
  }

  return { ok: false, error: `unsupported_op:${op}` }
}

async function fetchPlatformWorks(payload) {
  const platform = String((payload && payload.platform) || '').trim().toLowerCase()
  const urls = resolveWorksUrls(platform)
  if (!platform) return { ok: false, error: 'platform_required' }
  if (urls.length === 0) return { ok: false, error: `unsupported_platform:${platform}` }

  const partition = resolvePlatformPartition(platform)
  // 不做 cookie 预检：实测未登录也会下发会话 cookie（小红书 web_session），cookie 名不是
  // 登录判据。统一改为「加载作品页 → 看是否被 302 到登录页 / 是否出现登录表单」——
  // 与登录窗口用同一套权威信号（platform-works.isLoginStateResolved）。

  const win = new BrowserWindow({
    show: false,
    width: 1280,
    height: 900,
    webPreferences: {
      partition,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })
  try {
    const attempts = []
    for (const url of urls) {
      try {
        await win.loadURL(url)
        // 等 SPA 拉数据（登录态页面普遍是异步渲染）
        await new Promise((resolve) => setTimeout(resolve, 3500))
        const raw = await win.webContents.executeJavaScript(buildExtractionScript(), true)
        const extraction = JSON.parse(raw || '{}')
        const noteLinks = collectNoteLinks(extraction)
        // 权威判据：被 302 到登录页，或页面呈现登录表单 → 需要登录（不看 cookie）
        const stateRaw = await win.webContents.executeJavaScript(buildLoginStateScript(), true)
        const state = JSON.parse(stateRaw || '{}')
        if (!isLoginStateResolved(state) && noteLinks.length === 0) {
          attempts.push({ url, status: 'login_required', landed: String(state.url || '') })
          continue
        }
        if (looksLikeLoginRequired(extraction.text) && noteLinks.length === 0) {
          attempts.push({ url, status: 'login_required', signal: 'login_text' })
          continue
        }
        if (noteLinks.length > 0 || extraction.ssr) {
          return {
            ok: true,
            platform,
            source_url: url,
            note_links: noteLinks,
            titles: extraction.titles || [],
            page_text: extraction.text || '',
            ssr: extraction.ssr || null,
            attempts,
          }
        }
        attempts.push({ url, status: 'no_notes_found' })
      } catch (err) {
        attempts.push({ url, status: 'load_failed', error: err && err.message ? err.message : String(err) })
      }
    }
    return { ok: false, error: 'no_notes_found', platform, attempts }
  } finally {
    if (!win.isDestroyed()) win.destroy()
  }
}

/**
 * 笔记视频直链解析脚本：优先 <video> 的 currentSrc，其次 __INITIAL_STATE__ 的 masterUrl
 * （小红书视频常以 blob/HLS 播放，currentSrc 可能不可下载，masterUrl 才是 CDN mp4）。
 */
function buildNoteVideoScript() {
  return `(() => {
    try {
      const v = document.querySelector('video');
      let src = v ? (v.currentSrc || v.src || '') : '';
      // blob:/HLS 播放地址不可下载，必须走 __INITIAL_STATE__ 的 CDN masterUrl
      if (src.indexOf('blob:') === 0) src = '';
      const out = {
        video_url: src,
        title: document.title || '',
        page_text: ((document.body && document.body.innerText) || '').slice(0, 2000),
      };
      if (!out.video_url) {
        try {
          const s = window.__INITIAL_STATE__;
          const key = s && s.noteDetailMap ? Object.keys(s.noteDetailMap)[0] : '';
          const note = key ? s.noteDetailMap[key] : null;
          const n = (note && note.note) || null;
          const video = n && n.video;
          const stream = video && video.media && video.media.stream;
          const candidates = [
            stream && stream.h264 && stream.h264[0] && stream.h264[0].masterUrl,
            stream && stream.h265 && stream.h265[0] && stream.h265[0].masterUrl,
            stream && stream.av1 && stream.av1[0] && stream.av1[0].masterUrl,
            video && video.consumer && video.consumer.originVideoUrl,
            video && video.masterUrl,
            video && video.url,
          ].filter(Boolean);
          out.video_url = candidates[0] || '';
          if (!out.video_url) {
            const meta = document.querySelector('meta[property="og:video"]');
            if (meta) out.video_url = meta.getAttribute('content') || '';
          }
          if (n && n.title) out.title = n.title;
        } catch (e) {}
      }
      return JSON.stringify(out);
    } catch (e) {
      return JSON.stringify({ video_url: '', error: String(e) });
    }
  })()`;
}

/**
 * 解析单条笔记/视频链接为可下载的视频直链（带平台登录态分区）。
 *
 * 用户场景：给一条对标笔记链接（xhslink 短链或笔记页），不依赖「我的作品」列表。
 * 浏览仍在用户电脑上带登录态执行（平台风控拦截数据中心 IP），解析结果只回视频直链。
 */
async function fetchPlatformNoteVideo(payload) {
  const platform = String((payload && payload.platform) || 'xhs').trim().toLowerCase()
  const url = String((payload && payload.url) || '').trim()
  if (!url) return { ok: false, error: 'url_required' }
  const partition = resolvePlatformPartition(platform)
  const win = new BrowserWindow({
    show: false,
    width: 1280,
    height: 900,
    webPreferences: {
      partition,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })
  try {
    await win.loadURL(url)
    // 等 SPA 拉数据与视频元信息（笔记详情异步渲染）
    await new Promise((resolve) => setTimeout(resolve, 4500))
    const raw = await win.webContents.executeJavaScript(buildNoteVideoScript(), true)
    const data = JSON.parse(raw || '{}')
    if (!data.video_url) {
      return {
        ok: false,
        error: 'video_not_found',
        page_text: String(data.page_text || '').slice(0, 500),
      }
    }
    return {
      ok: true,
      platform,
      source_url: win.webContents.getURL(),
      video_url: String(data.video_url),
      title: String(data.title || ''),
      page_text: String(data.page_text || '').slice(0, 2000),
    }
  } catch (err) {
    return { ok: false, error: err && err.message ? err.message : String(err) }
  } finally {
    if (!win.isDestroyed()) win.destroy()
  }
}

async function uploadPlatformQr(platform, qrImage) {
  const accessToken = credentialStore ? credentialStore.load() : null
  const cfg = syncConfig()
  const apiBase = cfg && cfg.apiBase
  if (!accessToken || !apiBase) return { ok: false, reason: 'no_credential' }
  try {
    const resp = await fetch(
      `${apiBase}/platform-sessions/${encodeURIComponent(platform)}/qr`,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${accessToken}`,
          'X-Client-Type': 'desktop',
        },
        body: JSON.stringify(qrImage ? { qr_image: qrImage } : { clear: true }),
      },
    )
    const json = await resp.json().catch(() => null)
    if (!resp.ok || !json || json.code !== 'success') {
      return { ok: false, reason: (json && json.message) || `http_${resp.status}` }
    }
    return { ok: true }
  } catch (err) {
    return { ok: false, reason: err && err.message ? err.message : 'network_error' }
  }
}

/**
 * 采集登录窗口里的二维码并上报（前端在**对话内的动作卡**上直接展示让用户扫）。
 *
 * 为什么要把二维码镜像出去：用户在对话里被要求扫码时，二维码应当就在眼前，而不是让他
 * 去别的窗口找。做法：先按元素 rect 定位二维码（`buildQrRectScript`），截屏后按该 rect
 * 裁剪——整窗截图里二维码只占一小块，隔着屏幕扫「图里的图」成功率低。
 * 二维码是一次性临时图：登录成功/窗口关闭即清除（服务端也只在窗口打开期间有值）。
 */
async function captureAndUploadQr(win, platform) {
  try {
    const raw = await win.webContents.executeJavaScript(buildQrRectScript(), true)
    const rect = raw && raw !== 'null' ? JSON.parse(raw) : null
    const image = await win.webContents.capturePage(
      rect && rect.width > 0 && rect.height > 0 ? rect : undefined,
    )
    const png = image.toPNG()
    if (!png || png.length === 0) return { ok: false, reason: 'empty_capture' }
    const dataUrl = `data:image/png;base64,${png.toString('base64')}`
    return await uploadPlatformQr(platform, dataUrl)
  } catch (err) {
    console.warn(`[desktop] 采集登录二维码失败（忽略，用户仍可在窗口内扫码）: ${err && err.message}`)
    return { ok: false, reason: 'capture_failed' }
  }
}

async function clearPlatformSession(platformKey) {
  // 退出登录：删服务端记录 + 清本机持久分区（两处都要清，否则下次仍以旧登录态打开）
  const key = String(platformKey || '').trim().toLowerCase()
  if (!key) return { ok: false, reason: 'platform_required' }
  const accessToken = credentialStore ? credentialStore.load() : null
  const cfg = syncConfig()
  const apiBase = cfg && cfg.apiBase
  let serverOk = false
  let serverReason = ''
  if (accessToken && apiBase) {
    try {
      const resp = await fetch(`${apiBase}/platform-sessions/${encodeURIComponent(key)}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${accessToken}`, 'X-Client-Type': 'desktop' },
      })
      const json = await resp.json().catch(() => null)
      serverOk = resp.ok && json && json.code === 'success'
      if (!serverOk) serverReason = (json && json.message) || `http_${resp.status}`
    } catch (err) {
      serverReason = err && err.message ? err.message : 'network_error'
    }
  }
  try {
    const partition = resolvePlatformPartition(key)
    await session.fromPartition(partition).clearStorageData()
  } catch (err) {
    console.warn(`[desktop] 清 ${key} 持久分区失败: ${err && err.message ? err.message : err}`)
  }
  return { ok: serverOk, platform: key, reason: serverReason }
}

function resolveDesktopDeviceId() {
  // 本机设备标识（同步可读）：bridgeAccessInfo 就绪后用它的值；preload 早期
  // sendSync 阶段 bridgeAccessInfo 可能尚未初始化，直接读 device-id 文件兜底。
  try {
    if (bridgeAccessInfo && bridgeAccessInfo.deviceId) return bridgeAccessInfo.deviceId
    const filePath = deviceIdFilePath || path.join(app.getPath('userData'), 'device-id')
    return loadOrCreateDeviceId({ filePath }) || ''
  } catch (err) {
    console.warn(`[desktop] 解析本机 device_id 失败：${err && err.message}`)
    return ''
  }
}

function toDesktopConfig(serverCfg) {
  const serverCfgSafe = serverCfg || {}
  const origin = String(serverCfgSafe.api_origin || '').replace(/\/+$/, '')
  const prefixRaw = String(serverCfgSafe.api_prefix || '/api')
  const prefix = (prefixRaw.startsWith('/') ? prefixRaw : `/${prefixRaw}`).replace(/\/+$/, '') || '/api'
  return {
    apiBase: `${origin}${prefix}`,
    apiOrigin: origin,
    socketUrl: origin,
    socketPath: `${prefix}/socket.io`,
    appName: serverCfgSafe.app_name || '钰见我',
    // 桌面环境标识 + 设备身份：前端据此（a）判定"可创建本机知识库"，
    // （b）给请求带 X-Device-Id（本地库=设备私有可见性，2026-10-17）
    deviceId: resolveDesktopDeviceId(),
  }
}

function resolveCorsOrigin() {
  // renderer 加载自 file://（Origin: null），请求远程 API 属跨域；
  // 浏览器 CORS 会把响应拦掉。此处对已配置的 API origin 放宽 CORS 响应头。
  const cache = desktopConfigCache || (readDiskConfigCache() ? toDesktopConfig(readDiskConfigCache()) : null)
  return cache ? cache.apiOrigin : null
}

function readDiskConfigCache() {
  if (!serverConfigCachePath || !fs.existsSync(serverConfigCachePath)) return null
  try {
    const raw = JSON.parse(fs.readFileSync(serverConfigCachePath, 'utf-8'))
    if (raw && raw.api_origin) return raw
  } catch {
    // 缓存损坏忽略
  }
  return null
}

function applyServerConfig(serverCfg) {
  desktopRuntimeConfig = serverCfg
  desktopConfigCache = toDesktopConfig(serverCfg)
}

function broadcastConfig(config) {
  // contextBridge 注入的 window.__DESKTOP_CONFIG__ 是启动时只读快照，主进程无法直写；
  // 运行中刷新到的新配置通过该事件下发，renderer 用 preload 暴露的
  // onDesktopConfigChanged(callback) 订阅（返回取消函数）。
  for (const win of BrowserWindow.getAllWindows()) {
    win.webContents.send('desktop:config-changed', config)
  }
}

async function refreshServerConfig() {
  if (!serverConfigCachePath || serverConfigRefreshing) return
  serverConfigRefreshing = true
  try {
    const cfg = await loadServerConfig({
      entryOrigin: RESOLVED_ENTRY_ORIGIN,
      cachePath: serverConfigCachePath,
    })
    const next = toDesktopConfig(cfg)
    const prev = desktopConfigCache
    applyServerConfig(cfg)
    if (!prev || JSON.stringify(prev) !== JSON.stringify(next)) {
      broadcastConfig(next)
      const changedOrigin = prev && prev.apiOrigin !== next.apiOrigin
      if (changedOrigin) {
        console.warn(
          `[desktop] server config updated: api_origin changed from ${prev.apiOrigin} to ${next.apiOrigin}; ` +
            'renderer 已订阅 desktop:config-changed，若未热生效请重启应用',
        )
      }
    }
  } catch (err) {
    console.warn(`[desktop] refresh server config failed: ${err.message}`)
  } finally {
    serverConfigRefreshing = false
  }
}

function syncConfig() {
  if (!desktopConfigCache) {
    const serverCfg = readDiskConfigCache() || {
      api_origin: RESOLVED_ENTRY_ORIGIN,
      api_prefix: '/api',
      app_name: '钰见我',
    }
    applyServerConfig(serverCfg)
    void refreshServerConfig()
  }
  return desktopConfigCache
}

// 设备心跳间隔：服务端按 last_seen_at 判定租约（DEVICE_ONLINE_TTL_SECONDS = 300s），
// 本值须显著小于服务端租约；改动时需与服务端 desktop_device_service.py 同步核对。
const DEVICE_HEARTBEAT_INTERVAL_MS = 60_000
// 瞬时失败（超时/网络抖动）的快速重试间隔：60s 心跳 + 服务端 300s 租约虽能容忍偶发
// 失败，但服务端忙碌导致的一次超时会让本机能力在最长 60s 内保持「离线」；补一次 10s
// 重试可显著缩短窗口。仅对瞬时原因重试（401/无凭证重试无意义，等用户重新登录）。
const DEVICE_HEARTBEAT_RETRY_MS = 10_000
const DEVICE_TRANSIENT_FAILURES = new Set(['timeout', 'network_error'])
let deviceHeartbeatRetryTimer = null

function scheduleDeviceHeartbeatRetry() {
  if (deviceHeartbeatRetryTimer) return
  deviceHeartbeatRetryTimer = setTimeout(() => {
    deviceHeartbeatRetryTimer = null
    void registerThisDevice({ silent: true })
  }, DEVICE_HEARTBEAT_RETRY_MS)
  if (typeof deviceHeartbeatRetryTimer.unref === 'function') deviceHeartbeatRetryTimer.unref()
}

function clearDeviceHeartbeatRetry() {
  if (!deviceHeartbeatRetryTimer) return
  clearTimeout(deviceHeartbeatRetryTimer)
  deviceHeartbeatRetryTimer = null
}

function startDeviceHeartbeat() {
  if (deviceHeartbeatTimer) return
  deviceHeartbeatTimer = setInterval(() => {
    void registerThisDevice({ silent: true })
  }, DEVICE_HEARTBEAT_INTERVAL_MS)
  // 心跳定时器不应阻止进程退出
  if (typeof deviceHeartbeatTimer.unref === 'function') deviceHeartbeatTimer.unref()
}

function stopDeviceHeartbeat() {
  clearDeviceHeartbeatRetry()
  if (!deviceHeartbeatTimer) return
  clearInterval(deviceHeartbeatTimer)
  deviceHeartbeatTimer = null
}

/**
 * 启动/刷新设备网关常驻连接（凭注册成功后的凭证；token 每次启动重新生成）。
 * 失败只告警不影响主流程——网关不可用时服务端回退直连 bridge（gateway_mode=off 时本连接仅备用）。
 */
function startDeviceGateway() {
  if (!bridgeAccessInfo) return
  const cfg = syncConfig()
  if (!cfg || !cfg.socketUrl || !cfg.apiBase) return
  const gatewayConfig = {
    socketUrl: cfg.socketUrl,
    socketPath: cfg.socketPath,
    apiBase: cfg.apiBase,
    deviceId: bridgeAccessInfo.deviceId,
    bridgeToken: bridgeAccessInfo.token,
    bridgePort: Number(process.env.DESKTOP_BRIDGE_PORT || 9876),
  }
  try {
    if (!deviceGateway) {
      deviceGateway = createDeviceGateway(gatewayConfig)
      deviceGateway.start()
      return
    }
    deviceGateway.refreshCredentials(gatewayConfig)
  } catch (err) {
    console.warn(`[desktop] 设备网关启动失败: ${err && err.message ? err.message : err}`)
  }
}

function stopDeviceGateway() {
  if (!deviceGateway) return
  try {
    deviceGateway.stop()
  } catch (err) {
    /* 退出路径忽略 */
  }
}

async function registerThisDevice({ silent = false } = {}) {
  // 登录后把本机 bridge 地址与随机 token 上报服务端，按账号动态解析，
  // 解决「随机 token 无法与静态 DESKTOP_BRIDGE_* 对齐」的断链问题。
  // 该接口同时承担**心跳**职责：定时重复调用以刷新服务端 last_seen_at，
  // 使服务端能在本机关机/休眠后将其判为离线，不再向已离线的设备派发任务。
  //
  // 所有前置守卫都必须**留下可读日志**：静默 early-return 正是「桌面端在线却一直
  // 说未连接」这类故障长期查不出的原因（2026-10-14 实测：注册被静默跳过，
  // 服务端一直持有上一轮旧 bridge token，本机能力全 401 而日志里一行线索都没有）。
  if (!bridgeAccessInfo || !credentialStore) {
    console.warn('[desktop] 设备注册跳过: 桥信息/凭证存储未就绪（bridgeAccessInfo 或 credentialStore 为空）')
    // 启动早期状态：桥信息稍后才就绪，交给心跳定时器 60s 后重试（否则永久离线）
    startDeviceHeartbeat()
    return { ok: false, reason: 'not_ready' }
  }
  // 桥未绑定成功时**绝不注册**：注册会把「没人能连上的 token」写进服务端，
  // 让本机能力永久 401 且无任何用户可见症状（见桥 listen 的 error 处理注释）。
  if (!bridgeBound) {
    console.warn('[desktop] 设备注册跳过: 本机能力桥尚未绑定端口')
    startDeviceHeartbeat()
    return { ok: false, reason: 'bridge_not_bound' }
  }
  const accessToken = credentialStore.load()
  if (!accessToken) {
    console.warn('[desktop] 设备注册跳过: 本机无登录凭证（请在本客户端登录）')
    return { ok: false, reason: 'no_credential' }
  }
  const cfg = syncConfig()
  const apiBase = cfg && cfg.apiBase
  if (!apiBase) {
    console.warn('[desktop] 设备注册跳过: 服务端地址未解析（server-config 未就绪）')
    startDeviceHeartbeat()
    return { ok: false, reason: 'no_api_base' }
  }
  const result = await registerDevice({
    apiBase,
    accessToken,
    deviceId: bridgeAccessInfo.deviceId,
    bridgeOrigin: bridgeAccessInfo.origin,
    bridgeToken: bridgeAccessInfo.token,
    name: resolveDeviceName(),
    platform: process.platform,
    ...resolveSystemInfo({ appVersion: app.getVersion() }),
  })
  if (!result.ok) {
    console.warn(`[desktop] 设备注册失败: ${result.reason}`)
    // 瞬时失败（超时/网络抖动）：10s 后补一次，缩短服务端判离线窗口
    if (DEVICE_TRANSIENT_FAILURES.has(result.reason)) {
      scheduleDeviceHeartbeatRetry()
    }
    // 凭证失效是**用户必须知道**的故障：不提示的话，界面一切正常，只有本机能力
    // （文件/终端/浏览器/出片）持续不可用，用户无从自查（2026-10-13 实测：
    // 网页端登录把桌面端会话顶掉 → http_401，日志里只有一行 warning）。
    // 心跳每 60s 重试一次，故提示只发一次，避免刷屏。
    if (result.reason === 'http_401' && !credentialInvalidNotified) {
      credentialInvalidNotified = true
      notify(
        '桌面端登录已失效',
        '本机登录凭证已失效（通常是该账号在网页端或其它设备重新登录过）。' +
          '请在本客户端重新登录，本机能力（文件/终端/浏览器/视频出片）才能恢复。',
      )
    }
  } else {
    credentialInvalidNotified = false
    clearDeviceHeartbeatRetry()
    if (!silent) console.log('[desktop] 设备注册成功')
    startDeviceHeartbeat()
    startDeviceGateway()
  }
  if (!result.ok) {
    // 首次注册失败时也必须让心跳定时器接手重试：否则「启动瞬间服务端不可用」
    // （Docker/API 重启窗口、网关未起、本机桥尚未绑定端口）会让本机能力**永久离线**，
    // 只能靠用户手动重启客户端恢复（2026-11-22 实测：安装版在 API 重启窗口内启动，
    // 首次注册失败后无任何重试，设备 last_seen 一直停在几小时前）。
    // 只有「无登录凭证 / 凭证失效」不重试——那需要用户在客户端重新登录，
    // 登录流程会再调一次 registerThisDevice 并启动心跳。
    const needsUserAction = result.reason === 'no_credential' || result.reason === 'http_401'
    if (!needsUserAction) startDeviceHeartbeat()
  }
  return result
}

async function revokeThisDevice() {
  // 登出时吊销本机设备：避免服务端继续把该账号的本机操作转发到已登出的电脑。
  if (!bridgeAccessInfo || !credentialStore) return
  const accessToken = credentialStore.load()
  if (!accessToken) return
  const cfg = syncConfig()
  const apiBase = cfg && cfg.apiBase
  if (!apiBase) return
  const result = await revokeDevice({
    apiBase,
    accessToken,
    deviceId: bridgeAccessInfo.deviceId,
  })
  if (!result.ok) console.warn(`[desktop] 设备吊销失败: ${result.reason}`)
}

function broadcastWindowState() {
  if (!mainWindow || mainWindow.isDestroyed()) return
  for (const win of BrowserWindow.getAllWindows()) {
    if (!win.isDestroyed()) {
      win.webContents.send('window:maximized-changed', mainWindow.isMaximized())
    }
  }
}

function createWindow() {
  // 幂等：second-instance 与 whenReady 收尾可能同时到达，重复 new BrowserWindow
  // 会多开一个窗口（且两个窗口共用一个 mainWindow 引用，后一个会顶掉前一个）。
  if (mainWindow) {
    showActiveWindow()
    return
  }
  const savedState = loadState(windowStateFilePath)
  const options = computeWindowOptions(savedState, screen.getAllDisplays())

  mainWindow = new BrowserWindow({
    ...options,
    minWidth: 940,
    minHeight: 620,
    title: '钰见我',
    // dev 模式（electron.exe）任务栏图标取自这里；打包后由 exe 内嵌图标接管。
    icon: resolveAppIconPath(__dirname),
    show: false,
    // 自绘标题栏 + 胶囊窗口按钮：直接使用无边框窗口（frame:false）。
    // 历史实现用 titleBarStyle:'hidden' + 1px 透明 titleBarOverlay 隐藏系统按钮，
    // 但 Windows 上透明配色未生效：原生 min/max/close 仍以「裸按钮」叠在自绘胶囊
    // 按钮右侧（2026-12-11 登录页实测）。frame:false 不创建系统 caption，最小化/
    // 最大化/关闭/拖动全部由 DesktopTitleBar + windowControls bridge 接管。
    frame: false,
    backgroundColor: '#f7f7f7',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  })

  // 无边框窗口在部分 Windows 版本上会忽略 BrowserWindow.icon（任务栏回落 Electron 默认图标）；
  // 创建后再显式设置一次，确保 dev/打包模式都使用品牌图标。
  try {
    mainWindow.setIcon(resolveAppIconPath(__dirname))
  } catch {
    // 图标异常不阻断窗口创建（打包守卫已校验资源）
  }

  if (savedState && savedState.isMaximized) {
    mainWindow.maximize()
  }

  mainWindow.on('ready-to-show', () => {
    // 组件模式下主窗口只加载不显示（切回时秒开）；显示由 switchAppMode 统一裁决
    if (appModeState.mode === 'full') mainWindow.show()
  })
  mainWindow.on('maximize', broadcastWindowState)
  mainWindow.on('unmaximize', broadcastWindowState)
  mainWindow.on('close', (event) => {
    if (!isQuitting) {
      event.preventDefault()
      saveState(windowStateFilePath, mainWindow)
      mainWindow.hide()
    } else {
      saveState(windowStateFilePath, mainWindow)
    }
  })
  mainWindow.on('closed', () => {
    mainWindow = null
  })
  const devUrl = process.env.VITE_DEV_SERVER_URL
  if (devUrl) {
    mainWindow.loadURL(devUrl)
  } else {
    mainWindow.loadFile(resolveUiIndex())
  }
}

// 打包模式 UI 经 extraResources 落到 resources/ui-dist；开发模式回退源码 ui/dist。
function resolveUiIndex() {
  const packaged = path.join(process.resourcesPath || '', 'ui-dist', 'index.html')
  if (fs.existsSync(packaged)) {
    return packaged
  }
  // 开发模式：桌面构建产物是 ui/dist-desktop（base './'）。ui/dist 是 Web 构建（base '/'），
  // 在 file:// 下 assets 绝对路径全部 ERR_FILE_NOT_FOUND → 白屏（2026-11-18 实测）。
  const desktopBuild = path.join(__dirname, '..', 'ui', 'dist-desktop', 'index.html')
  if (fs.existsSync(desktopBuild)) {
    return desktopBuild
  }
  return path.join(__dirname, '..', 'ui', 'dist', 'index.html')
}

// 统一拦截所有窗口的 window.open / <a target="_blank">：
// 透明无边框窗口没有标签页，Electron 默认会新建一个 BrowserWindow —— 对下载链接
// 表现为「弹出一个空白应用窗口」（2026-11-24 实测：附件「下载附件」点一次多一个空窗）。
// 外链统一交给系统默认浏览器（下载也在浏览器里完成），应用内一律不新建窗口。
app.on('web-contents-created', (_event, contents) => {
  contents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(String(url || ''))) {
      shell.openExternal(url).catch(() => {})
    }
    return { action: 'deny' }
  })
})

app.whenReady().then(async () => {
  // 第二个实例已在模块顶部 app.quit()；这里再守一道，避免 quit 与 ready 竞态时
  // 仍然去启动 worker / 绑定 9876（那正是「多开抢端口」的根因）。
  if (!hasSingleInstanceLock) return

  // 移除默认应用菜单栏（File/Edit/View...），呈现原生客户端外观
  Menu.setApplicationMenu(null)

  // 麦克风/摄像头权限：renderer 以 file:// 加载（Origin: null），Electron 没有
  // 可交互的授权气泡，显式放行 media 权限，保证语音对话/录音在桌面端可用。
  // 说明：Windows 的「隐私和安全性 → 麦克风 → 允许桌面应用访问」仍是系统级
  // 闸门，应用无法绕过；被系统禁用时 getUserMedia 会报错，走 UI 的「麦克风不可用」。
  session.defaultSession.setPermissionRequestHandler((_webContents, permission, callback) => {
    callback(permission === 'media')
  })
  session.defaultSession.setPermissionCheckHandler((_webContents, permission) => permission === 'media')

  credentialStore = createCredentialStore({
    filePath: path.join(app.getPath('userData'), 'credential.bin'),
    safeStorage: safeStorage.isEncryptionAvailable() ? safeStorage : null,
  })
  serverConfigCachePath = path.join(app.getPath('userData'), 'server-config.json')
  windowStateFilePath = path.join(app.getPath('userData'), 'window-state.json')
  appModeFilePath = path.join(app.getPath('userData'), 'app-mode.json')
  appModeState = loadAppMode(appModeFilePath)
  // 展开态从落盘配置恢复（窗口重建后直接回到面板，而不是缩成胶囊）
  widgetExpanded = Boolean(appModeState.widgetExpanded)
  deviceIdFilePath = path.join(app.getPath('userData'), 'device-id')

  // renderer 以 file:// 加载（Origin: null），对配置的 API origin 放宽 CORS，
  // 使登录/业务请求不被浏览器同源策略拦截。
  session.defaultSession.webRequest.onHeadersReceived((details, callback) => {
    const apiOrigin = resolveCorsOrigin()
    const requestUrl = details.url || ''
    const matchesApi = apiOrigin && requestUrl.toLowerCase().startsWith(apiOrigin.toLowerCase())
    const responseHeaders = { ...details.responseHeaders }
    if (matchesApi) {
      // 不能使用 ACAO:'*'：renderer 请求携带凭据（request.ts 固定 credentials:'include'），
      // Fetch 规范禁止通配符与凭据同时出现，Chromium 会直接拦截该响应导致请求失败。
      // 改为回显请求的 Origin（file:// 页面为 "null"，dev server 为具体源），
      // 使 CORS 校验通过且保持凭据可用。
      const requestOrigin = details.requestHeaders?.['Origin'] || details.requestHeaders?.['origin'] || 'null'
      responseHeaders['Access-Control-Allow-Origin'] = [requestOrigin]
      responseHeaders['Access-Control-Allow-Credentials'] = ['true']
      responseHeaders['Access-Control-Allow-Headers'] = [
        'Content-Type, Authorization, X-Account-Id, X-Client-Type, X-Device-Id',
      ]
      responseHeaders['Access-Control-Allow-Methods'] = ['GET, POST, PUT, PATCH, DELETE, OPTIONS']
    }
    if (details.method === 'OPTIONS' && matchesApi) {
      return callback({ responseHeaders, statusLine: 'HTTP/1.1 204 No Content', statusCode: 204 })
    }
    callback({ responseHeaders })
  })

  // 桌面端请求统一打上 `X-Client-Type: desktop` 标记：服务端据此把登录会话**按环境隔离**
  // （网页登录只顶掉其它网页会话，不再把桌面端顶下线——否则本机能力整条 401）。
  // 注入放在主进程单点，前端（与网页共用同一份 UI）无需改造。
  session.defaultSession.webRequest.onBeforeSendHeaders((details, callback) => {
    const apiOrigin = resolveCorsOrigin()
    const requestUrl = details.url || ''
    if (apiOrigin && requestUrl.toLowerCase().startsWith(apiOrigin.toLowerCase())) {
      const headers = { ...details.requestHeaders }
      headers['X-Client-Type'] = 'desktop'
      return callback({ requestHeaders: headers })
    }
    callback({ requestHeaders: details.requestHeaders })
  })

  const tokens = {
    os: randomToken(),
    browser: randomToken(),
    computer: randomToken(),
    render: randomToken(),
    bridge: randomToken(),
  }

  // 解析 worker 端口：优先环境变量，其次默认值；被占用则自动顺延，
  // 避免与 Docker 容器映射（8766/8767）等冲突导致 worker 绑定失败。
  // 串行探测并互相排除已分配端口，避免两个 worker 顺延到同一端口。
  //
  // workerPorts 是**本次运行实际端口**的唯一权威：桥（云端调用路径）与本地 IPC
  // （回收站/浏览器/计算机控制）都必须读它。历史缺陷（2026-10-13 实测）：本地 IPC
  // 直接读 `process.env.X_PORT || 默认值`，当首选端口被残留 worker 占用、本实例顺延到
  // 8769+ 时，本地调用仍打向被占用的首选端口 → 命中**旧实例的孤儿 worker**（持有上一轮
  // token）→ 全部 401，而云端经桥调用却正常，用户侧表现为「界面里本机能力时好时坏」。
  const workerPorts = {}
  const preferOsPort = Number(process.env.OS_AUTOMATION_PORT || 8765)
  const preferBrowserPort = Number(process.env.BROWSER_AUTOMATION_PORT || 8766)
  const preferComputerPort = Number(process.env.COMPUTER_CONTROL_PORT || 8767)
  const preferRenderPort = Number(process.env.RENDER_WORKER_PORT || 8768)
  const osPort = await probePort(preferOsPort)
  const browserPort = await probePort(preferBrowserPort, 50, new Set([osPort]))
  const computerPort = await probePort(preferComputerPort, 50, new Set([osPort, browserPort]))
  const renderPort = await probePort(preferRenderPort, 50, new Set([osPort, browserPort, computerPort]))
  // 声纹接口（wake worker 内 HTTP）：与麦克风监听复用同一进程
  const preferWakeHttpPort = Number(process.env.WAKE_HTTP_PORT || 8791)
  wakeHttpPort = await probePort(
    preferWakeHttpPort,
    30,
    new Set([osPort, browserPort, computerPort, renderPort]),
  )
  wakeHttpToken = randomToken()
  workerPorts.os = osPort
  workerPorts.browser = browserPort
  workerPorts.computer = computerPort
  workerPorts.render = renderPort
  if (osPort !== preferOsPort) {
    console.log(`[desktop] os worker 端口 ${preferOsPort} 被占用，改用 ${osPort}`)
  }
  if (browserPort !== preferBrowserPort) {
    console.log(`[desktop] browser worker 端口 ${preferBrowserPort} 被占用，改用 ${browserPort}`)
  }
  if (computerPort !== preferComputerPort) {
    console.log(`[desktop] computer worker 端口 ${preferComputerPort} 被占用，改用 ${computerPort}`)
  }
  if (renderPort !== preferRenderPort) {
    console.log(`[desktop] render worker 端口 ${preferRenderPort} 被占用，改用 ${renderPort}`)
  }

  // 渲染运行时：Node 用 Electron 内置的（经 shim 包装），Chromium/ffmpeg/ffprobe
  // 随安装包分发（resources/render-runtime/，见 §0.5.2）。缺失时 worker 返回可读错误而非崩溃。
  // 组装逻辑抽到 render-worker.js（不依赖 Electron），以便 node --test 覆盖这段接线。
  //
  // 位置必须在**四个 worker 启动之前**：os worker 的 PATH 要复用同一个 runtimeDir
  //（见下方 runtimePathEnv——本机终端得能直接调用随包的 ffmpeg/ffprobe）。
  const { prepareRenderWorker, buildRenderWorkerEnv } = require('./render-worker')
  const { withRuntimeOnPath } = require('./render-runtime')
  const { runtime, cliShim } = prepareRenderWorker({
    resourcesDir: process.resourcesPath,
    env: process.env,
    execPath: process.execPath, // 必须原地引用，不可拷贝单文件
    userDataDir: app.getPath('userData'),
  })

  // 渲染运行时缺失提前暴露（worker 只在真正渲染时报错——"点了渲染才知道缺依赖"体验差）。
  // dev 指向 vendor/render-runtime/（package.json dev 脚本）、打包读 resources/render-runtime/。
  if (!fs.existsSync(runtime.cliJsPath)) {
    console.warn(
      `[desktop] 渲染运行时缺失（${runtime.cliJsPath}）：本机渲染不可用。` +
        '请运行 npm run stage:render 生成 desktop/vendor/render-runtime/，' +
        '或用 HYPERFRAMES_RUNTIME_DIR 指向已有运行时目录。',
    )
  } else {
    console.log(`[desktop] 渲染运行时就绪：${runtime.runtimeDir}`)
  }

  // 随包运行时目录进 PATH：本机终端可直接调用 ffmpeg/ffprobe 与随包 CLI。
  // 缺了它，小钰出片后无法自检成片（2026-10-19 实测：反复调用均找不到 ffprobe，
  // 撞到工具迭代上限中断，自检未完成）。
  const runtimePathEnv = withRuntimeOnPath({ env: process.env, runtimeDir: runtime.runtimeDir })
  console.log(`[desktop] 随包工具链已挂 PATH：${runtimePathEnv.PATH.split(path.delimiter)[0]}`)

  startWorker('os', {
    OS_AUTOMATION_TOKEN: tokens.os,
    OS_AUTOMATION_PORT: String(osPort),
    OS_AUTOMATION_SAFE_ROOT: process.env.OS_AUTOMATION_SAFE_ROOT || '',
    ...runtimePathEnv,
  })
  startWorker('browser', {
    BROWSER_AUTOMATION_TOKEN: tokens.browser,
    BROWSER_AUTOMATION_PORT: String(browserPort),
  })
  // 先托管 cua-driver daemon 再起 computer worker：worker 启动后探测 daemon 可达时
  // 自动选 cua 后端（后台定向控制，不抢焦点/不动真实光标）；不可用则回退 pyautogui。
  const cuaExe = resolveCuaDriverExe()
  void startCuaDriver().then((ok) => {
    if (ok) console.log('[desktop] cua-driver daemon 就绪（后台计算机控制已启用）')
    else if (!cuaExe) console.log('[desktop] cua-driver 未安装，计算机控制回退前台模式')
  })
  startWorker('computer', {
    COMPUTER_CONTROL_TOKEN: tokens.computer,
    COMPUTER_CONTROL_PORT: String(computerPort),
    CUA_DRIVER_EXE: cuaExe,
    YUJIANWO_RESOURCES_DIR: process.resourcesPath || '',
    // 电脑接管：动作轨迹上报 + 前台输入授权查询都经 bridge（worker 是独立进程，
    // 拿不到 Electron 渲染层；bridge 是最短的、已有鉴权的本机通道）
    COMPUTER_BRIDGE_URL: `http://127.0.0.1:${wakeBridgePort}/computer-activity`,
    COMPUTER_FOREGROUND_URL: `http://127.0.0.1:${wakeBridgePort}/computer-foreground`,
    COMPUTER_BRIDGE_TOKEN: tokens.bridge,
  })

  startWorker(
    'render',
    buildRenderWorkerEnv({
      renderToken: tokens.render,
      renderPort,
      runtime,
      cliShim,
    }),
  )

  bridgeServer = createBridge({
    // 平台页面抓取：需要 Electron 的 persist 分区，故由主进程进程内处理（不转发 worker）
    platformHandler: (payload) => {
      const action = String((payload && payload.action) || 'my_works').trim().toLowerCase()
      if (action === 'publish') return publishToPlatform(payload)
      if (action === 'note_video') return fetchPlatformNoteVideo(payload)
      return fetchPlatformWorks(payload)
    },
    // 本地知识库文件（产物落到稳定目录 / 解析时按需读取 / 删除移入回收站）
    localFileHandler: (payload) => handleLocalFileRequest(payload),
    // 电脑接管：worker 上报动作轨迹 / 查询接管授权（2026-12-10）
    computerActivityHandler: (payload) => handleComputerActivity(payload),
    computerForegroundQueryHandler: () => handleComputerTakeoverQuery(),
    // 唤醒词事件：worker → bridge → 主进程 → 渲染层（2026-12-10）
    wakeHandler: (payload) => handleWakeEvent(payload),
    token: tokens.bridge,
    // 统一 os worker token：bridge 内 /system、/cleanup、/mover、/defrag 等 target
    // 都靠它转发（漏传会让这些路由 401，2026-11-21 实测）。
    osToken: tokens.os,
    filePort: osPort,
    fileToken: tokens.os,
    recyclePort: osPort,
    recycleToken: tokens.os,
    snapshotPort: osPort,
    snapshotToken: tokens.os,
    execPort: osPort,
    execToken: tokens.os,
    browserPort,
    browserToken: tokens.browser,
    computerPort,
    computerToken: tokens.computer,
    renderPort,
    renderToken: tokens.render,
  })
  // 桥必须**确认绑上端口**后才允许注册设备。
  //
  // 历史缺陷（2026-10-12 实测）：`listen` 没有任何 `error` 处理。当机器上已有
  // 另一个桌面端实例占着 9876 时，本实例 listen 异步失败（EADDRINUSE）却继续
  // 运行，并照常把自己的随机 token 注册到服务端 —— 服务端于是持有「谁都连不上
  // 的 token」：真正的桥仍是旧实例（旧 token），所有本机能力调用永久 401，
  // 而客户端界面完全正常（已登录、窗口在、心跳在刷）。用户侧表现为
  // 「桌面端明明登录了却一直说未连接/凭据过期」，极难自查。
  //
  // 处置：绑定失败即把 bridgeAccessInfo 置空（registerThisDevice 的前置守卫会
  // 直接返回 not_ready，不再污染服务端凭据），并给出可操作的提示。
  bridgeBound = false
  bridgeServer.on('error', (err) => {
    const reason = err && err.code === 'EADDRINUSE'
      ? '端口已被另一个桌面端实例占用'
      : `监听失败（${err && err.code ? err.code : err}）`
    console.error(`[desktop] 本机能力桥启动失败：${reason}，本次不注册设备凭据`)
    bridgeAccessInfo = null
    notify('本机能力未启动', `${reason}。请关闭多余的桌面端窗口，只保留一个后重启。`)
  })
  wakeBridgePort = Number(process.env.DESKTOP_BRIDGE_PORT || 9876)
  bridgeServer.listen(wakeBridgePort, '127.0.0.1', () => {
    bridgeBound = true
    console.log(`[desktop] local capability bridge listening on 127.0.0.1:${wakeBridgePort}`)
    // 用户上次开启过唤醒词：桥就绪后自动恢复监听（静默失败由设置页的
    // 「未就绪」探测负责解释原因，不在这里弹窗打扰）。
    if (wakeSettings().enabled) {
      try {
        startWakeWordWorker(true)
      } catch (error) {
        console.warn('[desktop] 恢复唤醒词监听失败', error)
      }
    }
    // 桥**确认绑定后**才注册设备（bridgeBound 是 registerThisDevice 的前置守卫）。
    //
    // 历史缺陷（2026-10-14 实测）：此前用 setImmediate 立即触发注册，早于 listen 回调，
    // 被 `bridge_not_bound` 守卫**静默拦下且没有任何重试**；心跳又只在注册成功后才启动，
    // 于是「已登录用户冷启动」这条路径永远不注册——服务端一直持有上一轮的旧 bridge token，
    // 本机能力（出片/文件/终端）整条不可用，而客户端界面完全正常。注册必须由绑定成功驱动。
    void registerThisDevice()
  })

  // 记录本机 bridge 访问信息，供注册到服务端（账号维度动态解析）。
  bridgeAccessInfo = {
    deviceId: loadOrCreateDeviceId({ filePath: deviceIdFilePath }),
    origin: resolveBridgePublicOrigin({
      bridgePort: Number(process.env.DESKTOP_BRIDGE_PORT || 9876),
    }),
    token: tokens.bridge,
  }
  console.log(`[desktop] device_id=${bridgeAccessInfo.deviceId} bridge_origin=${bridgeAccessInfo.origin}`)

  ipcMain.on('desktop:get-config-sync', (event) => {
    event.returnValue = syncConfig()
  })
  ipcMain.handle('desktop:get-config', async () => {
    const cached = syncConfig()
    if (!desktopRuntimeConfig || desktopRuntimeConfig.api_origin === RESOLVED_ENTRY_ORIGIN) {
      await refreshServerConfig()
    }
    return desktopConfigCache || cached
  })
  // 目录选择器（创建本机知识库的"存储目录"用；桌面端专属能力）
  ipcMain.handle('desktop:pick-directory', async () => {
    const result = await dialog.showOpenDialog({
      title: '选择知识库存储目录',
      properties: ['openDirectory', 'createDirectory'],
    })
    if (result.canceled || !result.filePaths || result.filePaths.length === 0) {
      return { ok: false, cancelled: true }
    }
    return { ok: true, path: result.filePaths[0] }
  })

  // 文件选择器（桌面端本机文件中心/本机知识库导入用；返回真实路径，不经服务端字节）
  ipcMain.handle('desktop:pick-files', async () => {
    const result = await dialog.showOpenDialog({
      title: '选择本机文件',
      properties: ['openFile', 'multiSelections'],
    })
    if (result.canceled || !result.filePaths || result.filePaths.length === 0) {
      return { ok: false, cancelled: true }
    }
    return { ok: true, paths: result.filePaths }
  })

  // 「下载附件」保存到本机（2026-12-10）：桌面端不再走浏览器下载。
  // 由用户选择保存位置（默认「下载」目录 + 正确文件名），主进程流式写盘；
  // 写临时文件再改名，失败/取消不留半截文件。
  ipcMain.handle('desktop:save-file', async (event, payload = {}) => {
    const rawUrl = String(payload.url || '').trim()
    let parsed = null
    try {
      parsed = new URL(rawUrl)
    } catch {
      return { ok: false, error: 'invalid_url' }
    }
    if (!['http:', 'https:'].includes(parsed.protocol)) {
      return { ok: false, error: 'unsupported_protocol' }
    }
    const sanitizeFileName = (value) => {
      const raw = String(value || '').trim().split('\\').join('_').replace(/[\/:*?"<>|]/g, '_')
      const trimmed = raw.replace(/^\.+/, '').slice(0, 180)
      return trimmed || ''
    }
    let suggested = sanitizeFileName(payload.name)
    if (!suggested) {
      try {
        suggested = sanitizeFileName(decodeURIComponent(path.basename(parsed.pathname)))
      } catch {
        suggested = ''
      }
    }
    if (!suggested) suggested = 'download'
    const target = await dialog.showSaveDialog(mainWindow || undefined, {
      title: '保存文件',
      defaultPath: path.join(app.getPath('downloads'), suggested),
    })
    if (target.canceled || !target.filePath) {
      return { ok: true, cancelled: true }
    }
    const filePath = target.filePath
    const tempPath = `${filePath}.part`
    const taskId = crypto.randomUUID()
    try {
      const response = await fetch(rawUrl)
      if (!response.ok || !response.body) {
        return { ok: false, error: `HTTP ${response.status}` }
      }
      const total = Number(response.headers.get('content-length') || 0)
      const fileStream = fs.createWriteStream(tempPath)
      const { Readable } = require('stream')
      const body = Readable.fromWeb(response.body)
      let saved = 0
      let lastEmit = 0
      body.on('data', (chunk) => {
        saved += chunk.length
        const now = Date.now()
        if (now - lastEmit > 200) {
          lastEmit = now
          if (!event.sender.isDestroyed()) {
            event.sender.send('desktop:save-progress', { taskId, saved, total })
          }
        }
      })
      await new Promise((resolve, reject) => {
        body.pipe(fileStream)
        fileStream.on('finish', resolve)
        fileStream.on('error', reject)
        body.on('error', reject)
      })
      await fs.promises.rename(tempPath, filePath)
      if (!event.sender.isDestroyed()) {
        event.sender.send('desktop:save-progress', { taskId, saved, total: total || saved })
      }
      return { ok: true, path: filePath, size: saved }
    } catch (error) {
      try {
        await fs.promises.rm(tempPath, { force: true })
      } catch {
        /* ignore */
      }
      return { ok: false, error: error && error.message ? error.message : 'download_failed' }
    }
  })

  ipcMain.handle('desktop:list-local-files', async (_event, payload = {}) => {
    const documents = app.getPath('documents')
    const root = String(payload.root || '').trim() || resolveLocalKbRoot(documents)
    const directory =
      String(payload.directory || '').trim() ||
      localFileService.resolveFileCenterRoot(documents) ||
      root
    return localFileService.listEntries(root, directory)
  })

  ipcMain.handle('desktop:copy-local-file', async (_event, payload = {}) => {
    const documents = app.getPath('documents')
    const root = String(payload.root || '').trim() || resolveLocalKbRoot(documents)
    const targetDir =
      String(payload.targetDir || '').trim() ||
      localFileService.resolveFileCenterRoot(documents) ||
      root
    return localFileService.copyInto(root, payload.sourcePath, targetDir)
  })

  ipcMain.handle('desktop:copy-local-kb-file', async (_event, payload = {}) => {
    const documents = app.getPath('documents')
    const root = String(payload.root || '').trim() || resolveLocalKbRoot(documents)
    const kbId = String(payload.kbId || '').trim()
    if (!kbId) return { ok: false, error: 'knowledge_base_id_required' }
    const targetDir = path.join(root, '知识库', kbId)
    return localFileService.copyInto(root, payload.sourcePath, targetDir)
  })

  ipcMain.handle('desktop:open-local-path', async (_event, payload = {}) => {
    const target = String(payload.path || '').trim()
    if (!target || !fs.existsSync(target)) {
      return { ok: false, error: 'file_moved_or_deleted' }
    }
    const error = await shell.openPath(target)
    return error ? { ok: false, error } : { ok: true }
  })

  ipcMain.handle('desktop:reveal-local-path', async (_event, payload = {}) => {
    const target = String(payload.path || '').trim()
    if (!target || !fs.existsSync(target)) {
      return { ok: false, error: 'file_moved_or_deleted' }
    }
    shell.showItemInFolder(target)
    return { ok: true }
  })

  ipcMain.handle('desktop:delete-local-path', async (_event, payload = {}) => {
    const target = String(payload.path || '').trim()
    if (!target || !fs.existsSync(target)) {
      return { ok: true, removed: false }
    }
    try {
      await shell.trashItem(target)
      return { ok: true, removed: true }
    } catch (err) {
      return { ok: false, error: err && err.message ? err.message : String(err) }
    }
  })

  ipcMain.handle('desktop:get-credential', () => (credentialStore ? credentialStore.load() : null))
  ipcMain.handle('desktop:set-credential', async (_event, token) => {
    if (credentialStore && typeof token === 'string' && token) {
      const saved = credentialStore.save(token)
      // 登录成功即注册本机设备：服务端据此按账号动态解析 bridge 地址与 token。
      void registerThisDevice()
      return saved
    }
    return false
  })
  ipcMain.handle('desktop:clear-credential', async () => {
    // 先吊销设备（需要 token），再清本地凭证；否则服务端仍会向已登出设备转发本机操作。
    // 同时停止心跳与网关连接：登出后不应再上报，避免服务端把已登出设备判为在线。
    stopDeviceGateway()
    stopDeviceHeartbeat()
    await revokeThisDevice()
    if (credentialStore) credentialStore.clear()
    return true
  })
  // 供 renderer 在登录后主动触发设备注册（凭证同步为异步，避免竞态漏注册）。
  ipcMain.handle('desktop:register-device', () => registerThisDevice())
  // 平台登录态（小红书等）：打开扫码窗口 → 采集 storage_state → 加密上报服务端
  ipcMain.handle('platform:login', (_event, payload) =>
    openPlatformLoginWindow(payload && payload.platform, {
      wait: !(payload && payload.wait === false),
    }),
  )
  ipcMain.handle('platform:logout', (_event, payload) =>
    clearPlatformSession(payload && payload.platform),
  )
  ipcMain.handle('platform:list', async () => {
    const catalog = await fetchPlatformCatalog()
    return catalog || { platforms: [], sessions: [] }
  })
  ipcMain.handle('desktop:worker-versions', () => {
    const result = {}
    for (const [name, child] of workers.entries()) {
      result[name] = { running: Boolean(child && !child.killed), pid: child.pid, version: null }
    }
    return result
  })
  ipcMain.handle('desktop:set-launch-at-login', (_event, enabled) => {
    app.setLoginItemSettings({ openAtLogin: Boolean(enabled) })
    return true
  })
  ipcMain.handle('desktop:get-launch-at-login', () => app.getLoginItemSettings().openAtLogin)
  ipcMain.handle('desktop:check-for-updates', () => {
    if (!autoUpdater) {
      return { ok: false, reason: 'updater_disabled' }
    }
    checkForUpdates({ manual: true })
    return { ok: true }
  })
  ipcMain.handle('desktop:quit-and-install', () => {
    if (!autoUpdater) {
      return { ok: false, reason: 'updater_disabled' }
    }
    // 仅在 update-downloaded 之后调用有效；置 isQuitting 让窗口关闭走正常退出而非最小化到托盘
    isQuitting = true
    setImmediate(() => autoUpdater.quitAndInstall())
    return { ok: true }
  })

  ipcMain.handle('workers:status', () => {
    const result = {}
    for (const [name, child] of workers.entries()) {
      result[name] = { running: !child.killed, pid: child.pid }
    }
    return result
  })

  // 本地 IPC 一律读 workerPorts（本次运行实际端口），不读 env/默认值——
  // 首选端口被占用时本实例已顺延，读 env 会打到别的实例的残留 worker（见上方注释）。
  ipcMain.handle('recycle:list', (_event, payload) =>
    callLocalWorker(`http://127.0.0.1:${workerPorts.os}/recycle`, tokens.os, {
      ...payload,
      op: 'list',
    }),
  )
  ipcMain.handle('recycle:restore', (_event, payload) =>
    callLocalWorker(`http://127.0.0.1:${workerPorts.os}/recycle`, tokens.os, {
      ...payload,
      op: 'restore',
    }),
  )
  ipcMain.handle('browser:action', (_event, payload) =>
    callLocalWorker(`http://127.0.0.1:${workerPorts.browser}/browser`, tokens.browser, payload),
  )
  ipcMain.handle('computer:control', (_event, payload) =>
    callLocalWorker(`http://127.0.0.1:${workerPorts.computer}/control`, tokens.computer, payload),
  )
  ipcMain.handle('wake:status', () => wakeStatusPayload())
  ipcMain.handle('cua:status', () => cuaDriverStatus())
  // 开关/唤醒词/就绪状态统一走这里：设置页只调一次即落盘 + 生效
  ipcMain.handle('wake:enable', (_event, payload = {}) => {
    const nextKeyword = sanitizeWakeKeyword(payload && payload.keyword)
    appModeState = {
      ...appModeState,
      wakeEnabled: true,
      wakeKeyword: nextKeyword,
    }
    persistAppMode()
    // 若此前是「仅声纹接口」实例，先停掉再用监听模式重启
    if (workers.has('wake') && !workers.get('wake').killed) stopWorker('wake')
    startWakeWordWorker(true)
    return wakeStatusPayload()
  })
  ipcMain.handle('wake:disable', () => {
    appModeState = { ...appModeState, wakeEnabled: false }
    persistAppMode()
    stopWakeWordWorker()
    return wakeStatusPayload()
  })
  // 只改唤醒词（开关状态不变）：运行中则重启 worker 以生效
  ipcMain.handle('wake:configure', (_event, payload = {}) => {
    appModeState = {
      ...appModeState,
      wakeKeyword: sanitizeWakeKeyword(payload && payload.keyword),
    }
    persistAppMode()
    if (workers.has('wake') && !workers.get('wake').killed) {
      stopWorker('wake')
      startWakeWordWorker()
    }
    return wakeStatusPayload()
  })
  ipcMain.handle('wake:probe', () => probeWakeReadiness())
  // ------------------------------------------------------------------
  // 声纹（云端只存向量；提取/比对都在本机 worker）
  // ------------------------------------------------------------------
  ipcMain.handle('voiceprint:status', async () => {
    try {
      return await callWakeHttp('/status', { method: 'GET' })
    } catch (error) {
      return { ok: false, error: error && error.message ? error.message : 'status_failed' }
    }
  })
  // 录入：渲染层录音（16k/单声道/16bit WAV）→ 本机提取向量 → 返回给渲染层上传云端
  ipcMain.handle('voiceprint:enroll', async (_event, payload = {}) => {
    const bytes = payload && payload.wav
    if (!bytes) return { ok: false, error: 'missing_audio' }
    try {
      return await callWakeHttp('/enroll', {
        body: Buffer.from(bytes),
      })
    } catch (error) {
      return { ok: false, error: error && error.message ? error.message : 'enroll_failed' }
    }
  })
  // 同步：渲染层从云端取到向量后，写入本机缓存供唤醒时比对
  ipcMain.handle('voiceprint:cache', async (_event, payload = {}) => {
    const embedding = String((payload && payload.embedding) || '')
    if (!embedding) return { ok: false, error: 'missing_embedding' }
    try {
      return await callWakeHttp('/cache', {
        body: JSON.stringify({ embedding }),
      })
    } catch (error) {
      return { ok: false, error: error && error.message ? error.message : 'cache_failed' }
    }
  })
  ipcMain.handle('voiceprint:clear-local', async () => {
    try {
      return await callWakeHttp('/cache', { method: 'DELETE' })
    } catch (error) {
      return { ok: false, error: error && error.message ? error.message : 'clear_failed' }
    }
  })
  // 试一下：录一段音频与已缓存声纹比对（设置页反馈阈值是否合适）
  ipcMain.handle('voiceprint:verify', async (_event, payload = {}) => {
    const bytes = payload && payload.wav
    if (!bytes) return { ok: false, error: 'missing_audio' }
    try {
      return await callWakeHttp('/verify', { body: Buffer.from(bytes) })
    } catch (error) {
      return { ok: false, error: error && error.message ? error.message : 'verify_failed' }
    }
  })
  // PC 客户端形态切换（完整 ↔ 组件）：渲染进程与托盘共用同一实现
  ipcMain.handle('app:get-mode', () => appModePayload())
  ipcMain.handle('app:switch-mode', (_event, mode) => switchAppMode(mode))
  ipcMain.handle('app:complete-onboarding', (_event, payload = {}) => {
    appModeState = {
      ...appModeState,
      mode: normalizeMode(payload.mode, appModeState.mode),
      chosen: true,
      tutorialDone: payload.tutorialDone !== false,
    }
    persistAppMode()
    broadcastAppMode()
    // 选择完成且教程结束 → 收成胶囊；仍在教程中 → 保持展开显示 coach
    setWidgetExpanded(!appModeState.tutorialDone)
    return appModePayload()
  })
  ipcMain.handle('widget:set-expanded', (_event, expanded) => setWidgetExpanded(expanded))
  ipcMain.handle('widget:set-pinned', (_event, pinned) => setWidgetPinned(pinned))
  ipcMain.handle('widget:set-background', (_event, value) => setWidgetBackground(value))
  ipcMain.handle('widget:set-status-peek', (_event, height) => setWidgetStatusPeek(height))
  ipcMain.handle('widget:open-in-full', (_event, target) => {
    openInFullPanel(target)
    return true
  })

  ipcMain.handle('shell:openExternal', (_event, url) => {
    if (typeof url === 'string' && /^https?:\/\//i.test(url)) {
      shell.openExternal(url)
    }
  })

  // ---- 电脑接管（按需降级 + 幽灵光标，2026-12-10）----
  // 语义：开关只决定"允不允许自动降级到前台 GUI"；覆盖层的出现/消失由
  // worker 的前台动作上报驱动（空闲 4s 自动消失），不是常驻开关。
  ipcMain.handle('computer:foreground-get', () => computerForegroundSnapshot())
  ipcMain.handle('computer:foreground-set', (_event, mode) => setComputerForegroundMode(mode))
  // 状态条上的「停止」：立即结束本次 GUI 会话并让覆盖层消失
  ipcMain.on('computer:gui-stop', () => endComputerGuiSession('user'))
  ipcMain.handle('computer:gui-stop', () => {
    endComputerGuiSession('user')
    return computerForegroundSnapshot()
  })
  // 覆盖层渲染层就绪：补发状态与最近一次动作（避免窗口初始化期间丢首帧）
  ipcMain.on('computer:overlay-ready', (event) => {
    computerOverlayReady = true
    try {
      event.sender.send('computer:foreground-state', computerForegroundSnapshot())
      if (lastComputerActivity) {
        event.sender.send('computer:activity', lastComputerActivity)
      }
    } catch {
      /* 忽略 */
    }
  })
  // 状态条区域是否接收鼠标：只有指针进入条内才关掉穿透，让「停止」可点
  ipcMain.on('computer:overlay-bar-interactive', (event, interactive) => {
    if (!computerOverlayWindow || computerOverlayWindow.isDestroyed()) return
    if (event.sender !== computerOverlayWindow.webContents) return
    try {
      computerOverlayWindow.setIgnoreMouseEvents(!interactive, { forward: true })
    } catch {
      /* 忽略 */
    }
  })

  /**
   * 取用户选中文件的**真实本地路径**（2026-12-04 附件统一入口）。
   *
   * 为什么需要：Web 的安全模型把 `File.path` 拿掉了，`<input type=file>` 只能拿到
   * 一个虚拟 File 对象；而对话附件要支持「几个 G 的本机视频/PPT 不上传、就地解析」，
   * 就必须有真实路径。Electron 的 `webUtils.getPathForFile()` 是官方支持的取法。
   *
   * 安全边界（三点原则之「防呆」）：
   * - 只在主进程算路径，渲染进程拿不到任意文件系统的读取权；
   * - 返回值只回传给调用它的窗口（`event.sender`），不广播；
   * - 后续真正读字节要经 worker 的路径校验（安全根 + 会话授权根），
   *   单靠这里给的路径并不能绕过读取限制。
   */
  ipcMain.handle('desktop:get-path-for-file', (event, file) => {
    try {
      const { webUtils } = require('electron')
      if (!webUtils || typeof webUtils.getPathForFile !== 'function') return ''
      // 只接受来自本应用窗口的请求
      const senderUrl = String(event?.senderFrame?.url || '')
      if (!senderUrl) return ''
      const resolved = webUtils.getPathForFile(file)
      return typeof resolved === 'string' ? resolved : ''
    } catch (err) {
      console.warn('[desktop] 取本地文件路径失败:', err && err.message)
      return ''
    }
  })

  tray = createTray({
    onShow: showActiveWindow,
    onQuit: () => {
      isQuitting = true
      app.quit()
    },
    getStatus: workerStatusSnapshot,
    onCheckUpdates: () => checkForUpdates({ manual: true }),
    getAppMode: () => appModeState.mode,
    onSwitchMode: (mode) => switchAppMode(mode),
    onReplayTutorial: () => replayAppTutorial(),
  })

  // 更新检查前先读取服务端门控清单（admin 可关推送 / 切换更新包地址）
  configureUpdater({ getApiBase: () => (syncConfig() || {}).apiBase })

  setupUpdater({
    onStatus: (status, meta) => {
      if (status === 'available') notify('钰见我 有更新可用', '正在后台下载，完成后将提示安装')
      if (status === 'downloaded') notify('钰见我 更新已就绪', '重启应用即可完成更新')
      // 仅手动检查时提示「已是最新」；自动巡检每天都会 not-available，无差别提示会变成噪音
      if (status === 'not-available' && meta && meta.manual) {
        notify('钰见我 已是最新版本', '当前无需更新')
      }
      for (const win of BrowserWindow.getAllWindows()) {
        win.webContents.send('desktop:update-status', {
          status,
          version: (meta && meta.version) || null,
          releaseNotes: (meta && meta.releaseNotes) || '',
          manual: Boolean(meta && meta.manual),
        })
      }
    },
    onError: (err) => {
      console.warn(`[desktop] updater error: ${err && err.message}`)
    },
  })

  // 启动延迟检查一次 + 此后每日巡检；此前 checkForUpdates 仅有 IPC 手动触发，
  // 用户不主动点就永远不会检查更新，导致新版本无法到达用户。
  schedulePeriodicChecks()

  // 自绘标题栏的窗口控制：从 event.sender 反查窗口，不收窗口 id 参数（安全）
  ipcMain.on('window:minimize', (event) => {
    BrowserWindow.fromWebContents(event.sender)?.minimize()
  })
  ipcMain.on('window:toggle-maximize', (event) => {
    const win = BrowserWindow.fromWebContents(event.sender)
    if (!win) return
    if (win.isMaximized()) {
      win.unmaximize()
    } else {
      win.maximize()
    }
  })
  ipcMain.on('window:close', (event) => {
    BrowserWindow.fromWebContents(event.sender)?.close()
  })
  ipcMain.handle('window:is-maximized', (event) => {
    const win = BrowserWindow.fromWebContents(event.sender)
    return Boolean(win && win.isMaximized())
  })

  createWindow()
  // 默认组件：主窗口加载但隐藏，只显示顶部胶囊
  showActiveWindow()
})

app.on('window-all-closed', () => {
  // 关闭到托盘：窗口全关仍驻留（worker 与桥继续服务），托盘"退出"才真正退出
  if (process.platform !== 'darwin') {
    // 不 quit；仅当无托盘（如初始化异常）时兜底退出
    if (!tray) {
      isQuitting = true
      app.quit()
    }
  }
})

// macOS：点击 Dock 图标时把托盘里的窗口唤回来（Windows 由单实例 second-instance 承担）
app.on('activate', () => {
  if (hasSingleInstanceLock) showMainWindow()
})

app.on('before-quit', () => {
  isQuitting = true
  stopDeviceGateway()
  stopDeviceHeartbeat()
  for (const name of [...workers.keys()]) stopWorker(name)
  stopCuaDriver()
  if (bridgeServer) bridgeServer.close()
})
