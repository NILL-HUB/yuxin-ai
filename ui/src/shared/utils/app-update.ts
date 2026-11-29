/**
 * App 更新检查（仅原生壳内生效）。
 *
 * 与桌面 electron-updater 同策但独立：先问后端 `/app-update-manifest` 是否允许
 * 推送（admin 可单独关停），再比对当前壳版本与发布版本，有新版就引导下载。
 *
 * 为什么不让 Web 弹更新：Web 端永远是最新构建，只有安装包需要更新。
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
}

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
 * 检查更新。任何异常都返回「无更新」——更新检查绝不能阻断 App 启动。
 */
export const checkAppUpdate = async (): Promise<AppUpdateDecision> => {
  const currentVersion = await getCurrentAppVersion()
  if (!isNativeApp()) {
    return { hasUpdate: false, currentVersion, manifest: null }
  }
  try {
    const response = await get<{ data: AppUpdateManifest }>('/app-update-manifest')
    const manifest = response.data ?? null
    if (!manifest?.enabled) {
      return { hasUpdate: false, currentVersion, manifest }
    }
    // 发布目录里还没版本（version 为空）视为无更新，不报错
    const target = String(manifest.version || manifest.latest_version || '')
    if (!target || !manifest.url) {
      return { hasUpdate: false, currentVersion, manifest }
    }
    return {
      hasUpdate: compareVersion(target, currentVersion) > 0,
      currentVersion,
      manifest,
    }
  } catch {
    return { hasUpdate: false, currentVersion, manifest: null }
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
