'use strict'

// 平台登录态采集（扫码登录窗口）的**纯逻辑**部分：不依赖 Electron，便于 `node --test` 覆盖。
//
// 为什么把逻辑抽出来：main.js 顶层 require('electron') 无法在 node --test 里加载，
// 而「判定是否已登录」与「构造 storage_state」是这段链路最容易写错、又最该被测试的部分
// （判定条件写错 → 用户明明扫码成功却提示未登录；采集范围写错 → 登录态不全、复用即失效）。

const PLATFORM_PARTITION_PREFIX = 'persist:platform-'
const DEFAULT_POLL_INTERVAL_MS = 2000
// main.js 使用的别名（同值单一来源）
const PLATFORM_LOGIN_POLL_INTERVAL_MS = DEFAULT_POLL_INTERVAL_MS
const DEFAULT_LOGIN_TIMEOUT_MS = 5 * 60 * 1000

/**
 * Electron 持久分区名：`persist:` 前缀让 Chromium 把 cookie/localStorage 落到磁盘，
 * 下次启动仍在 → 登录态复用（不需要自己造 cookie jar）。
 */
function resolvePlatformPartition(platform) {
  const key = String(platform || '').trim().toLowerCase()
  if (!key) throw new Error('platform 不能为空')
  return `${PLATFORM_PARTITION_PREFIX}${key}`
}

/**
 * 判定「是否已登录」：cookies 中出现任一关键 cookie 名即视为成功。
 *
 * 为什么按 cookie 名判定而不是页面文案：登录页文案随版本变，cookie 名是登录态本身；
 * 且扫码成功后服务端必然下发会话 cookie（小红书 web_session 等）。
 */
function isLoggedIn(cookies, loginCookieNames) {
  const names = new Set(
    (loginCookieNames || []).map((item) => String(item || '').trim().toLowerCase()).filter(Boolean),
  )
  if (names.size === 0) return false
  for (const cookie of cookies || []) {
    const name = String((cookie && cookie.name) || '').trim().toLowerCase()
    if (name && names.has(name)) return true
  }
  return false
}

/**
 * 只保留目标平台域下的 cookie（避免把其它站点的登录态一起上报）。
 * 域匹配用**后缀**语义：`.xiaohongshu.com` 应覆盖 `www.xiaohongshu.com`。
 */
function filterPlatformCookies(cookies, cookieDomains) {
  const domains = (cookieDomains || [])
    .map((item) => String(item || '').trim().toLowerCase().replace(/^\./, ''))
    .filter(Boolean)
  if (domains.length === 0) return []
  return (cookies || []).filter((cookie) => {
    const domain = String((cookie && cookie.domain) || '').trim().toLowerCase().replace(/^\./, '')
    if (!domain) return false
    return domains.some((allowed) => domain === allowed || domain.endsWith(`.${allowed}`))
  })
}

/**
 * 构造 Playwright 兼容的 storage_state：{cookies: [...], origins: [{origin, localStorage: [...]}]}
 *
 * localStorage 由调用方从页面上下文读出（`Object.entries(localStorage)` 的形式），
 * 这里只做形状归一与脏数据剔除——两种消费方（本机 Playwright / 服务端存档）都吃这一份。
 */
function buildStorageState(cookies, localStorageEntries) {
  const normalizedCookies = (cookies || [])
    .filter((cookie) => cookie && cookie.name)
    .map((cookie) => ({
      name: String(cookie.name),
      value: String(cookie.value == null ? '' : cookie.value),
      domain: String(cookie.domain || ''),
      path: String(cookie.path || '/'),
      expires: Number.isFinite(Number(cookie.expirationDate)) ? Number(cookie.expirationDate) : -1,
      httpOnly: Boolean(cookie.httpOnly),
      secure: Boolean(cookie.secure),
      sameSite: cookie.sameSite ? String(cookie.sameSite) : 'Lax',
    }))

  const origins = []
  for (const entry of localStorageEntries || []) {
    const origin = String((entry && entry.origin) || '').trim()
    const items = (entry && entry.items) || []
    if (!origin) continue
    const localStorage = items
      .filter((pair) => Array.isArray(pair) && pair.length >= 2)
      .map((pair) => ({ name: String(pair[0]), value: String(pair[1] == null ? '' : pair[1]) }))
    origins.push({ origin, localStorage })
  }
  return { cookies: normalizedCookies, origins }
}

/**
 * 登录窗口的参数（可测）：标题/尺寸/是否可缩放。
 * 480×720 竖版接近手机屏，扫码提示与二维码在多数平台都按竖屏布局。
 */
function buildLoginWindowOptions(platformName) {
  return {
    width: 520,
    height: 760,
    resizable: true,
    minimizable: true,
    maximizable: false,
    fullscreenable: false,
    title: `${platformName || '平台'}登录`,
  }
}

module.exports = {
  PLATFORM_PARTITION_PREFIX,
  DEFAULT_POLL_INTERVAL_MS,
  PLATFORM_LOGIN_POLL_INTERVAL_MS,
  DEFAULT_LOGIN_TIMEOUT_MS,
  resolvePlatformPartition,
  isLoggedIn,
  filterPlatformCookies,
  buildStorageState,
  buildLoginWindowOptions,
}
