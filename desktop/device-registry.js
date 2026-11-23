const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const crypto = require('node:crypto')

// 桌面端 bridge 的默认对外地址：服务端（Docker 容器）经 host.docker.internal
// 可达宿主机回环。非容器部署可用 DESKTOP_BRIDGE_PUBLIC_ORIGIN 覆盖为 127.0.0.1。
const DEFAULT_BRIDGE_PUBLIC_ORIGIN = 'http://host.docker.internal:9876'
// 注册/心跳超时：8s 在服务端忙碌（长任务/多代理编排）时几乎必然超时，
// 连续超时会让服务端把设备判离线（本机能力整条不可用）。放宽到 20s。
const REGISTER_TIMEOUT_MS = 20000

function loadOrCreateDeviceId({ filePath } = {}) {
  if (!filePath) return ''
  try {
    if (fs.existsSync(filePath)) {
      const raw = fs.readFileSync(filePath, 'utf-8').trim()
      if (raw) return raw
    }
  } catch {
    // 读取失败按缺失处理，重新生成
  }
  const deviceId = crypto.randomUUID()
  try {
    fs.mkdirSync(path.dirname(filePath), { recursive: true })
    fs.writeFileSync(filePath, deviceId, 'utf-8')
  } catch {
    // 落盘失败仍返回内存值：本次会话可用，下次重新生成
  }
  return deviceId
}

function resolveBridgePublicOrigin({ env = process.env, bridgePort } = {}) {
  const configured = String(env.DESKTOP_BRIDGE_PUBLIC_ORIGIN || '').trim()
  if (configured) return configured.replace(/\/+$/, '')
  const port = Number(bridgePort || env.DESKTOP_BRIDGE_PORT || 9876)
  return `${DEFAULT_BRIDGE_PUBLIC_ORIGIN.replace(/:\d+$/, '')}:${port}`
}

/**
 * 系统明细：展示成「Windows 11 25H2 · x64 · v0.1.50」。
 *
 * `process.platform` 是 win32/darwin/linux，不是位数也不是系统版本；Windows 11
 * 需要看构建号（>=22000），UA 里拿不到，只有桌面端主进程能准确上报。
 *
 * 版本号用**用户认得的发布版本**（22H2/23H2/25H2…），不暴露内核构建号——
 * 「Build 26200」普通用户看不懂，也不是他们判断系统的口径。
 */
const WINDOWS_RELEASES = {
  // Windows 11
  22000: { name: 'Windows 11', version: '21H2' },
  22621: { name: 'Windows 11', version: '22H2' },
  22631: { name: 'Windows 11', version: '23H2' },
  26100: { name: 'Windows 11', version: '24H2' },
  26200: { name: 'Windows 11', version: '25H2' },
  // Windows 10（已停止功能更新，仍可能有存量设备）
  10240: { name: 'Windows 10', version: '1507' },
  10586: { name: 'Windows 10', version: '1511' },
  14393: { name: 'Windows 10', version: '1607' },
  15063: { name: 'Windows 10', version: '1703' },
  16299: { name: 'Windows 10', version: '1709' },
  17134: { name: 'Windows 10', version: '1803' },
  17763: { name: 'Windows 10', version: '1809' },
  18362: { name: 'Windows 10', version: '1903' },
  18363: { name: 'Windows 10', version: '1909' },
  19041: { name: 'Windows 10', version: '2004' },
  19042: { name: 'Windows 10', version: '20H2' },
  19043: { name: 'Windows 10', version: '21H1' },
  19044: { name: 'Windows 10', version: '21H2' },
  19045: { name: 'Windows 10', version: '22H2' },
}

function resolveWindowsSystem(build) {
  if (WINDOWS_RELEASES[build]) return WINDOWS_RELEASES[build]
  if (!build) return { name: 'Windows', version: '' }
  // 未登记的新构建：只给大版本，不回退到内核号
  return { name: build >= 22000 ? 'Windows 11' : 'Windows 10', version: '' }
}

function resolveSystemInfo({ appVersion = '' } = {}) {
  let osName = ''
  let osVersion = ''
  try {
    const systemVersion =
      typeof process.getSystemVersion === 'function'
        ? process.getSystemVersion()
        : os.release()
    if (process.platform === 'win32') {
      const parts = String(systemVersion || '').split('.')
      const build = Number(parts[2] || 0)
      const resolved = resolveWindowsSystem(build)
      osName = resolved.name
      osVersion = resolved.version
    } else if (process.platform === 'darwin') {
      osName = 'macOS'
      osVersion = String(systemVersion || '')
    } else if (process.platform === 'linux') {
      osName = 'Linux'
      osVersion = String(os.release() || '')
    } else {
      osName = process.platform || ''
    }
  } catch {
    // 读不到系统版本不影响注册（展示层回退 platform 标签）
  }
  let arch = ''
  try {
    arch = os.arch() || ''
  } catch {}
  return {
    // 与 registerDevice 入参同名（camelCase），由 registerDevice 在 HTTP 边界统一
    // 转成 os_name/client_version 等 snake_case。两处各用一套命名会静默丢字段——
    // 2026-11-24 实测：arch 同名所以落了库，其余三项因 snake/camel 不匹配全为空。
    osName,
    osVersion,
    arch,
    clientVersion: String(appVersion || ''),
  }
}

function resolveDeviceName({ env = process.env } = {}) {
  const configured = String(env.DESKTOP_DEVICE_NAME || '').trim()
  if (configured) return configured
  try {
    return os.hostname() || ''
  } catch {
    return ''
  }
}

async function registerDevice({
  apiBase,
  accessToken,
  deviceId,
  bridgeOrigin,
  bridgeToken,
  name = '',
  platform = '',
  osName = '',
  osVersion = '',
  arch = '',
  clientVersion = '',
  fetchImpl,
  timeoutMs = REGISTER_TIMEOUT_MS,
} = {}) {
  const fetchFn = fetchImpl || globalThis.fetch
  const base = String(apiBase || '').replace(/\/+$/, '')
  if (!base || !accessToken || !deviceId || !bridgeOrigin || !bridgeToken) {
    return { ok: false, reason: 'invalid_params' }
  }
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const resp = await fetchFn(`${base}/desktop/devices/register`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${accessToken}`,
      },
      body: JSON.stringify({
        device_id: deviceId,
        bridge_origin: bridgeOrigin,
        bridge_token: bridgeToken,
        name,
        platform,
        os_name: osName,
        os_version: osVersion,
        arch,
        client_version: clientVersion,
      }),
      signal: controller.signal,
    })
    if (!resp.ok) {
      return { ok: false, reason: `http_${resp.status}` }
    }
    const json = await resp.json().catch(() => ({}))
    if (json && json.code && json.code !== 'success') {
      return { ok: false, reason: json.code }
    }
    return { ok: true, data: (json && json.data) || null }
  } catch (err) {
    return { ok: false, reason: err && err.name === 'AbortError' ? 'timeout' : 'network_error' }
  } finally {
    clearTimeout(timer)
  }
}

async function revokeDevice({
  apiBase,
  accessToken,
  deviceId,
  fetchImpl,
  timeoutMs = REGISTER_TIMEOUT_MS,
} = {}) {
  const fetchFn = fetchImpl || globalThis.fetch
  const base = String(apiBase || '').replace(/\/+$/, '')
  if (!base || !accessToken || !deviceId) {
    return { ok: false, reason: 'invalid_params' }
  }
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    const resp = await fetchFn(
      `${base}/desktop/devices/${encodeURIComponent(deviceId)}/revoke`,
      {
        method: 'POST',
        headers: { Authorization: `Bearer ${accessToken}` },
        signal: controller.signal,
      },
    )
    if (!resp.ok) return { ok: false, reason: `http_${resp.status}` }
    return { ok: true }
  } catch (err) {
    return { ok: false, reason: err && err.name === 'AbortError' ? 'timeout' : 'network_error' }
  } finally {
    clearTimeout(timer)
  }
}

module.exports = {
  resolveSystemInfo,
  DEFAULT_BRIDGE_PUBLIC_ORIGIN,
  loadOrCreateDeviceId,
  resolveBridgePublicOrigin,
  resolveDeviceName,
  registerDevice,
  revokeDevice,
}
