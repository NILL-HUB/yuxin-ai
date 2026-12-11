let autoUpdater = null
try {
  ;({ autoUpdater } = require('electron-updater'))
} catch {
  autoUpdater = null
}

// 启动延迟检查 + 每日巡检间隔。延迟是为了错开应用启动流程（窗口/worker/注册）。
const STARTUP_CHECK_DELAY_MS = 30 * 1000
const DAILY_CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000

// 读取「更新推送门控清单」的超时（服务端 GET /desktop/update-manifest）。
const MANIFEST_TIMEOUT_MS = 8000

// 本次检查是否由用户手动触发：仅用于决定「已是最新版本」要不要提示用户。
// 自动巡检每天都会 not-available，若无差别地提示会变成噪音。
let manualCheckPending = false
let periodicTimer = null

// 模块级状态出口：setupUpdater 注入后，**所有提前返回路径也必须回推终态**。
// 2026-10-13 实测缺陷：update_enabled=false（默认值）时手动检查被静默跳过，
// 前端等不到 desktop:update-status 事件 → 按钮永久停在「正在检查更新」。
let statusSink = null

// 手动检查看门狗：electron-updater 在网络挂起等场景下可能长时间无任何终态事件，
// 到点按失败回推，保证 UI 一定能收敛。
let manualCheckTimeoutMs = 20 * 1000
let manualCheckWatchdog = null

function clearManualWatchdog() {
  if (manualCheckWatchdog) {
    clearTimeout(manualCheckWatchdog)
    manualCheckWatchdog = null
  }
}

function emitStatus(status, payload = {}) {
  if (statusSink) statusSink(status, payload)
}

function armManualWatchdog() {
  clearManualWatchdog()
  manualCheckWatchdog = setTimeout(() => {
    manualCheckWatchdog = null
    if (manualCheckPending) {
      manualCheckPending = false
      emitStatus('error', { manual: true, reason: 'timeout' })
    }
  }, manualCheckTimeoutMs)
  if (typeof manualCheckWatchdog.unref === 'function') manualCheckWatchdog.unref()
}

// 由 main.js 注入：返回当前 API base（syncConfig().apiBase）。
// updater 不直接依赖 server-config，便于单测注入替身。
let apiBaseResolver = null

function configureUpdater({ getApiBase } = {}) {
  apiBaseResolver = typeof getApiBase === 'function' ? getApiBase : null
}

// 从 UpdateInfo 提取 UI 需要的字段：版本号 + 更新历程（releaseNotes 由发布端写进 latest.yml）
function pickUpdateInfo(info) {
  return {
    version: (info && info.version) || null,
    releaseNotes: normalizeReleaseNotes(info && info.releaseNotes),
  }
}

// electron-updater 的 releaseNotes 可能是 string、Array<{version, note}> 或 null，统一为字符串。
// 只展示从第一个版本小节（## x.y.z）开始的内容：文件头部的维护说明/模板文字曾被原样
// 打进 latest.yml 展示给用户（2026-12-11 0.1.56 实测），这里在显示侧再兜一层。
const RELEASE_NOTES_HEADING_RE = /^#{2,3}\s*\d+\.\d+\.\d+\s*$/m

function trimToVersionSection(text) {
  const trimmed = String(text || '').trim()
  if (!trimmed) return ''
  const match = trimmed.match(RELEASE_NOTES_HEADING_RE)
  return match && match.index !== undefined ? trimmed.slice(match.index).trim() : trimmed
}

function normalizeReleaseNotes(notes) {
  if (!notes) return ''
  if (typeof notes === 'string') return trimToVersionSection(notes)
  if (Array.isArray(notes)) {
    return trimToVersionSection(
      notes
        .map((item) => (item && item.note) || '')
        .filter(Boolean)
        .join('\n'),
    )
  }
  return ''
}

// 检查更新前读取服务端门控清单：管理员关闭推送（enabled=false）时客户端静默跳过。
// 返回 null 表示不可达（接口失败/无 apiBase），调用方按「保持既有行为」降级。
async function fetchUpdateManifest() {
  if (!apiBaseResolver) return null
  const apiBase = String(apiBaseResolver() || '').replace(/\/+$/, '')
  if (!apiBase) return null
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), MANIFEST_TIMEOUT_MS)
  try {
    const resp = await fetch(`${apiBase}/desktop/update-manifest`, { signal: controller.signal })
    if (!resp.ok) return null
    const json = await resp.json().catch(() => ({}))
    const data = (json && json.data) || {}
    return {
      enabled: Boolean(data.enabled),
      feed_url: String(data.feed_url || '').replace(/\/+$/, ''),
    }
  } catch {
    return null
  } finally {
    clearTimeout(timer)
  }
}

function setupUpdater({ onStatus, onError, onProgress } = {}) {
  // 先挂状态出口：即使更新器缺失（autoUpdater=null），checkForUpdates 的终态回推也要有接收方
  statusSink = typeof onStatus === 'function' ? onStatus : null
  if (!autoUpdater) return null
  autoUpdater.autoDownload = true
  autoUpdater.autoInstallOnAppQuit = true
  autoUpdater.on('checking-for-update', () =>
    onStatus && onStatus('checking', { manual: manualCheckPending }),
  )
  autoUpdater.on('update-available', (info) => {
    clearManualWatchdog()
    onStatus && onStatus('available', { manual: manualCheckPending, ...pickUpdateInfo(info) })
    manualCheckPending = false
  })
  autoUpdater.on('update-not-available', () => {
    clearManualWatchdog()
    onStatus && onStatus('not-available', { manual: manualCheckPending })
    manualCheckPending = false
  })
  autoUpdater.on('download-progress', (progress) => onProgress && onProgress(progress))
  autoUpdater.on('update-downloaded', (info) => {
    clearManualWatchdog()
    onStatus && onStatus('downloaded', { manual: manualCheckPending, ...pickUpdateInfo(info) })
    manualCheckPending = false
  })
  autoUpdater.on('error', (err) => {
    clearManualWatchdog()
    onError && onError(err)
    // 失败也要回推给 UI：否则按钮会停在「正在检查」无从知晓结果
    onStatus && onStatus('error', { manual: manualCheckPending })
    manualCheckPending = false
  })
  return autoUpdater
}

async function checkForUpdates({ manual = false } = {}) {
  if (!autoUpdater) {
    // 无可用更新器（electron-updater 缺失）：同样必须有终态，不能静默返回
    emitStatus('error', { manual, reason: 'updater_disabled' })
    return
  }
  // 先问服务端「是否允许推送」：admin 关闭后新版本不会到达任何客户端。
  const manifest = await fetchUpdateManifest()
  if (manifest && manifest.enabled === false) {
    manualCheckPending = false
    // 管理员未开启推送：**手动检查**必须给出明确终态（此前静默跳过 → UI 卡在「正在检查」）；
    // 自动巡检保持静默（无 UI 消费方，且每天都会触发，回推只会变噪音）。
    if (manual) emitStatus('disabled', { manual: true })
    return
  }
  // 管理员配置了更新包地址则覆盖打包内置 feed，便于随时切换托管位置。
  if (manifest && manifest.feed_url) {
    try {
      autoUpdater.setFeedURL({ provider: 'generic', url: manifest.feed_url })
    } catch (err) {
      console.warn(`[desktop] set feed url failed: ${err && err.message}`)
    }
  }
  manualCheckPending = manual
  if (manual) armManualWatchdog()
  autoUpdater.checkForUpdatesAndNotify().catch((err) => {
    console.warn(`[desktop] check for updates failed: ${err && err.message}`)
    clearManualWatchdog()
    manualCheckPending = false
    // error 事件通常已回推；promise 直接 reject 而未触发事件时这里兜底，避免 UI 卡住
    emitStatus('error', { manual, reason: 'check_failed' })
  })
}

// 启动后延迟检查一次，此后每日巡检。定时器 unref，不阻止进程退出。
// 这是「更新能真正到达用户」的关键：此前 checkForUpdates 只在 IPC 手动触发，
// 用户不主动点就永远不会检查。
function schedulePeriodicChecks() {
  if (!autoUpdater) return
  const startupTimer = setTimeout(() => {
    void checkForUpdates()
  }, STARTUP_CHECK_DELAY_MS)
  if (typeof startupTimer.unref === 'function') startupTimer.unref()
  if (periodicTimer) return
  periodicTimer = setInterval(() => {
    void checkForUpdates()
  }, DAILY_CHECK_INTERVAL_MS)
  if (typeof periodicTimer.unref === 'function') periodicTimer.unref()
}

module.exports = {
  setupUpdater,
  configureUpdater,
  checkForUpdates,
  schedulePeriodicChecks,
  normalizeReleaseNotes,
  fetchUpdateManifest,
  autoUpdater,
  // 测试注入点（生产不调用）：替换 autoUpdater 与看门狗时长，便于覆盖终态回推与超时路径
  __setAutoUpdater: (mock) => {
    autoUpdater = mock
  },
  __setManualCheckTimeoutMs: (ms) => {
    manualCheckTimeoutMs = Number(ms) || manualCheckTimeoutMs
  },
}
