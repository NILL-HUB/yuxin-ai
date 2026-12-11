import { Capacitor, registerPlugin } from '@capacitor/core'

/**
 * 应用权限统一入口（Android App 内）。
 *
 * ## 为什么需要（2026-12-11）
 *
 * Android 6+ 的危险权限（录音 / 相机 / 通知）**必须运行时授权**，系统不允许「安装即
 * 授权」。能做对的是两件事，避免用户「点错一次、永久用不了」：
 * 1. **首次进入应用时集中申请**（而不是用到语音按钮才弹，用户不知道为什么要给）；
 * 2. **被拒后给一键去设置**（系统不会再弹窗；没有入口就是死路）。
 *
 * 原生侧唯一实现：`mobile/android/app/src/main/java/ai/yujianwo/mobile/AppPermissionsPlugin.java`
 * （alias：`microphone` / `camera` / `notifications`）。
 *
 * ## 平台语义
 *
 * - **Web / 桌面**：一律视为 `granted`（浏览器自己管权限，本模块不介入）；
 * - **Android 13 以下**：`notifications` 恒为 `granted`（该权限不存在）。
 */

export type AppPermissionAlias = 'microphone' | 'camera' | 'notifications'
export type AppPermissionState = 'granted' | 'denied' | 'prompt' | 'prompt-with-rationale'

interface AppPermissionsNative {
  check(): Promise<Record<AppPermissionAlias, AppPermissionState>>
  request(options: { permissions: AppPermissionAlias[] }): Promise<Record<AppPermissionAlias, AppPermissionState>>
  openSettings(): Promise<void>
}

const AppPermissions = registerPlugin<AppPermissionsNative>('AppPermissions')

/** 是否运行在原生 App（Android/iOS 壳）——仅此时才需要本模块的权限动作 */
export const isNativeApp = (): boolean => {
  try {
    return Capacitor.isNativePlatform()
  } catch {
    return false
  }
}

/** 读当前权限状态；非原生端全按 granted（不介入浏览器权限） */
export const checkAppPermissions = async (): Promise<Record<AppPermissionAlias, AppPermissionState>> => {
  if (!isNativeApp()) {
    return { microphone: 'granted', camera: 'granted', notifications: 'granted' }
  }
  try {
    return await AppPermissions.check()
  } catch {
    // 插件缺失（旧包）时按 granted 处理，避免每次进首页弹无谓提示
    return { microphone: 'granted', camera: 'granted', notifications: 'granted' }
  }
}

/**
 * 申请缺少的权限（已 granted 的不重复弹；被永久拒绝的立即返回 denied）。
 *
 * 返回值统一为申请后的状态，调用方据 `denied` 提示「去设置」。
 */
export const requestAppPermissions = async (
  aliases: AppPermissionAlias[],
): Promise<Record<AppPermissionAlias, AppPermissionState>> => {
  if (!isNativeApp()) return checkAppPermissions()
  try {
    return await AppPermissions.request({ permissions: aliases })
  } catch {
    return checkAppPermissions()
  }
}

/** 打开本应用的系统设置页（用户永久拒绝后的唯一自救路径） */
export const openAppPermissionSettings = async (): Promise<void> => {
  if (!isNativeApp()) return
  try {
    await AppPermissions.openSettings()
  } catch {
    /* 设备不支持时静默：调用方已给出文案指引 */
  }
}

/**
 * 首次进入应用时的集中授权：只申请「还没授予且还能弹框（prompt）」的权限。
 *
 * 为什么跳过 `denied`：被拒绝过的权限再调 request 会立刻返回 denied 且**不弹窗**，
 * 反复调用只会让用户以为按钮坏了——这种情况交给「去设置」引导。
 *
 * 返回需要用户去设置手动开启的 alias 列表（denied）。
 */
export const ensureInitialAppPermissions = async (
  aliases: AppPermissionAlias[] = ['microphone', 'notifications'],
): Promise<AppPermissionAlias[]> => {
  const before = await checkAppPermissions()
  const requestable = aliases.filter((alias) => {
    const state = before[alias]
    return state === 'prompt' || state === 'prompt-with-rationale'
  })
  const after = requestable.length ? await requestAppPermissions(requestable) : before
  return aliases.filter((alias) => after[alias] === 'denied')
}
