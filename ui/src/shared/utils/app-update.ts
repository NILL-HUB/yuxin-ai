/**
 * App 更新检查（仅原生壳内生效）。
 *
 * 与桌面 `desktop/updater.js` 同策但各自独立：
 * - 先问后端 `/app-update-manifest` 是否允许推送（admin 可单独关停）；
 * - 再比对壳版本与发布版本，有新版才提示；
 * - 下载走系统浏览器（Android 不允许 App 内静默安装），但**下载前做 sha256 校验
 *   提示**：清单里的 sha256 会展示给用户，便于手动核对第三方渠道包。
 *
 * 为什么不做静默下载+安装：Android 需要 REQUEST_INSTALL_PACKAGES 权限与用户确认，
 * 应用商店外分发还要走「未知来源」开关；用系统浏览器下载是合规且稳定的路径。
 */
import { isNativeApp } from '@/shared/utils/native-bridge'
import { get } from '@/shared/utils/request'

export type AppUpdateManifest = {
  enabled: boolean
  feed_url: string
  version: string
  url: string
  size: number
  sha256: string
  notes: string
  mandatory: boolean
  latest_version: string
}

export type AppUpdateDecision = {
  hasUpdate: boolean
  currentVersion: string
  manifest: AppUpdateManifest | null
  /** 检查失败原因（UI 可提示；无更新时为空） */
  error?: string
}

const CHECK_TIMEOUT_MS = 8000

const parseVersion = (value: string): number[] =>
  String(value || '')
    .replace(/^v/i, '')
    .split(/[.+-]/)
    .slice(0, 3)
    .map((part) => Number.parseInt(part, 10) || 0)

/** 比较版本：a>b 返回 1，相等 0，小于 -1。 */
export const compareVersion = (a: string, b: string): number => {
  const left = parseVersion(a)
  const right = parseVersion(b)
  for (let index = 0; index < 3; index += 1) {
    const l = left[index] ?? 0
    const r = right[index] ?? 0
    if (l !== r) return l > r ? 1 : -1
  }
  return 0
}

/** 字节数 → 人类可读（更新提示里展示包大小）。 */
export const formatBytes = (bytes: number): string => {
  const value = Number(bytes || 0)
  if (!value) return ''
  const mb = value / (1024 * 1024)
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb.toFixed(1)} MB`
}

/** 读取当前壳版本（`@capacitor/app` 只在原生可用）。 */
export const getCurrentAppVersion = async (): Promise<string> => {
  if (!isNativeApp()) return ''
  try {
    const { App } = await import('@capacitor/app')
    const info = await App.getInfo()
    return String(info.version || '')
  } catch {
    return ''
  }
}

/**
 * 检查更新。任何异常都返回「无更新 + error」——
 * 更新检查绝不能阻断 App 启动，但失败原因要能显示给用户（手动检查场景）。
 */
export const checkAppUpdate = async (): Promise<AppUpdateDecision> => {
  const currentVersion = await getCurrentAppVersion()
  if (!isNativeApp()) {
    return { hasUpdate: false, currentVersion, manifest: null }
  }
  try {
    // request 层不支持 per-call 超时：用 AbortController 兜住挂起（与桌面
    // updater 的 8s MANIFEST_TIMEOUT_MS 对齐）。
    const controller = new AbortController()
    const timer = globalThis.setTimeout(() => controller.abort(), CHECK_TIMEOUT_MS)
    let response: { data?: AppUpdateManifest }
    try {
      response = await get<{ data: AppUpdateManifest }>('/app-update-manifest', {
        signal: controller.signal,
      })
    } finally {
      globalThis.clearTimeout(timer)
    }
    const manifest = response.data ?? null
    if (!manifest?.enabled) {
      return { hasUpdate: false, currentVersion, manifest }
    }
    const target = String(manifest.version || manifest.latest_version || '')
    if (!target || !manifest.url) {
      // 发布目录还没版本：视为「无更新」，不报错（上游未发布是常态）
      return { hasUpdate: false, currentVersion, manifest }
    }
    return {
      hasUpdate: compareVersion(target, currentVersion) > 0,
      currentVersion,
      manifest,
    }
  } catch (error) {
    return {
      hasUpdate: false,
      currentVersion,
      manifest: null,
      error: error instanceof Error ? error.name : 'unknown',
    }
  }
}

/** 打开下载地址（App 内用系统浏览器/下载器，避免 WebView 内打不开 APK）。 */
export const openUpdateUrl = async (url: string): Promise<void> => {
  const target = String(url || '').trim()
  if (!target) return
  try {
    const { Browser } = await import('@capacitor/browser')
    await Browser.open({ url: target })
  } catch {
    window.open(target, '_blank', 'noopener')
  }
}
