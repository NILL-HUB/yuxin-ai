const fs = require('node:fs')
const path = require('node:path')

// 内置入口域名：桌面端首次启动从这里拉取 desktop-config 决定 API 地址。
// 生产默认 openllm.cloud；开发/自测可用环境变量 DESKTOP_ENTRY_ORIGIN 覆盖
// （如 http://127.0.0.1 指向本地后端，admin 端可配桌面连接地址后自动跟随）。
const PRODUCTION_ENTRY_ORIGIN = 'https://yjwai.cn'
// 解析内置入口：显式环境变量 > 开发版安装包（连本机） > 生产域名。
// 开发版判定按 productName / package name 里的 Dev 标识（打包脚本 dist:dev 会写成
// 「钰见我 Dev」/ yujianwo-desktop-dev），目的是让开发版与生产版同机共存时各连各的后端。
function resolveDefaultEntryOrigin({ appName = '', env = process.env, packaged = true } = {}) {
  // 环境变量只服务开发模式（npm start / 未打包运行）。安装包必须完全按应用名判定：
  // Windows 上删除用户环境变量后 explore.exe 仍持有旧环境块，双击启动的进程会继承
  // 旧值——曾导致生产版被旧 DESKTOP_ENTRY_ORIGIN 强指到本地（2026-11-27 实测）。
  if (!packaged) {
    const explicit = String(env.DESKTOP_ENTRY_ORIGIN || '').trim()
    if (explicit) return explicit
  }
  if (/(^|[\s_.-])dev($|[\s_.-])/i.test(String(appName || ''))) return 'http://127.0.0.1'
  return PRODUCTION_ENTRY_ORIGIN
}

// 兼容旧导入：模块级常量按当前进程默认（测试/无 electron 场景即生产域名）
const DEFAULT_ENTRY_ORIGIN = resolveDefaultEntryOrigin()
const FETCH_TIMEOUT_MS = 8000

async function loadServerConfig({ entryOrigin = DEFAULT_ENTRY_ORIGIN, cachePath, fetchImpl } = {}) {
  const fetchFn = fetchImpl || globalThis.fetch
  try {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS)
    let resp
    try {
      resp = await fetchFn(`${entryOrigin}/api/desktop-config`, { signal: controller.signal })
    } finally {
      clearTimeout(timer)
    }
    if (resp.ok) {
      const json = await resp.json()
      const data = json?.data
      if (data?.api_origin) {
        const cfg = {
          api_origin: String(data.api_origin).replace(/\/+$/, ''),
          api_prefix: data.api_prefix || '/api',
          app_name: data.app_name || '钰见我',
        }
        if (cachePath) {
          fs.mkdirSync(path.dirname(cachePath), { recursive: true })
          fs.writeFileSync(cachePath, JSON.stringify(cfg), 'utf-8')
        }
        return cfg
      }
    }
  } catch {
    // 网络失败/超时走缓存/默认
  }
  if (cachePath && fs.existsSync(cachePath)) {
    try {
      return JSON.parse(fs.readFileSync(cachePath, 'utf-8'))
    } catch {
      // 缓存损坏忽略
    }
  }
  return { api_origin: entryOrigin, api_prefix: '/api', app_name: '钰见我' }
}

module.exports = {
  loadServerConfig,
  DEFAULT_ENTRY_ORIGIN,
  PRODUCTION_ENTRY_ORIGIN,
  resolveDefaultEntryOrigin,
}
