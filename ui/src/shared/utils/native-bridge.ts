/**
 * 原生桥接（Capacitor）：只在 App 内生效，Web/桌面端全部走原有实现。
 *
 * 设计约定
 * --------
 * - **能力探测而非环境判断**：调用前先看插件是否真的可用（`Capacitor.isPluginAvailable`），
 *   避免 Web 端因为动态 import 失败抛错；
 * - **失败一律回退**：原生扫码失败/用户取消时返回 null，由调用方走 Web 兜底
 *   （浏览器 getUserMedia + jsQR），保证 H5 与 App 行为一致；
 * - 所有动态 import 都在函数内，不进首屏包。
 */

type CapacitorGlobal = {
  isNativePlatform?: () => boolean
  isPluginAvailable?: (name: string) => boolean
}

const capacitor = (): CapacitorGlobal | undefined =>
  (globalThis as unknown as { Capacitor?: CapacitorGlobal }).Capacitor

/** 是否运行在 Capacitor 原生壳内（App）。 */
export const isNativeApp = (): boolean => {
  try {
    return Boolean(capacitor()?.isNativePlatform?.())
  } catch {
    return false
  }
}

const hasPlugin = (name: string): boolean => {
  try {
    return Boolean(capacitor()?.isPluginAvailable?.(name))
  } catch {
    return false
  }
}

/**
 * 原生扫码：返回扫到的文本，取消/失败返回 null（调用方回退 Web 扫码）。
 *
 * 为什么 App 内优先原生：WebView 的 getUserMedia 在低版本 Android WebView、
 * 非 https 或部分 ROM 上会失败；MLKit 原生扫码不受这些限制。
 */
export const scanQrNative = async (): Promise<string | null> => {
  if (!hasPlugin('BarcodeScanner')) return null
  try {
    const { BarcodeScanner } = await import('@capacitor-mlkit/barcode-scanning')
    const { supported } = await BarcodeScanner.isSupported()
    if (!supported) return null
    const permission = await BarcodeScanner.requestPermissions()
    if (permission.camera !== 'granted' && permission.camera !== 'limited') {
      return null
    }
    const { barcodes } = await BarcodeScanner.scan()
    return barcodes?.[0]?.rawValue || null
  } catch {
    // 用户取消也会抛（"scan canceled"），统一返回 null 让调用方决定后续
    return null
  }
}

/**
 * 保存文本/二进制到设备（App 内写相册或文档目录，Web 端返回 null 走浏览器下载）。
 */
export const saveFileNative = async (
  data: Blob,
  filename: string,
): Promise<boolean> => {
  if (!hasPlugin('Filesystem')) return false
  try {
    const { Filesystem, Directory } = await import('@capacitor/filesystem')
    const buffer = await data.arrayBuffer()
    // base64 编码（Capacitor Filesystem 在 WebView 内需要 base64 写二进制）
    let binary = ''
    const bytes = new Uint8Array(buffer)
    for (let index = 0; index < bytes.length; index += 1) {
      binary += String.fromCharCode(bytes[index])
    }
    await Filesystem.writeFile({
      path: filename,
      data: btoa(binary),
      directory: Directory.Documents,
      recursive: true,
    })
    return true
  } catch {
    return false
  }
}

/**
 * 调起系统分享（保存到相册/发给好友）。
 */
export const shareNative = async (
  title: string,
  text: string,
  url?: string,
): Promise<boolean> => {
  if (!hasPlugin('Share')) return false
  try {
    const { Share } = await import('@capacitor/share')
    await Share.share({ title, text, url, dialogTitle: title })
    return true
  } catch {
    return false
  }
}

export type PushRegistration = {
  token: string
  platform: 'android' | 'ios'
}

/**
 * 注册原生推送并返回设备 token（失败返回 null）。
 *
 * 后端需要拿到 token 才能通过 FCM/厂商通道下发；Web 端不支持，
 * 返回 null 由调用方继续使用既有 Web Push 逻辑。
 */
export const registerNativePush = async (
  onToken: (registration: PushRegistration) => void,
  onNotification?: (payload: Record<string, unknown>) => void,
): Promise<boolean> => {
  if (!hasPlugin('PushNotifications')) return false
  try {
    const { PushNotifications } = await import('@capacitor/push-notifications')
    const permission = await PushNotifications.requestPermissions()
    if (permission.receive !== 'granted') return false
    await PushNotifications.register()

    PushNotifications.addListener('registration', (token: { value: string }) => {
      onToken({
        token: token.value,
        platform: isNativeApp() ? 'android' : 'ios',
      })
    })
    PushNotifications.addListener('pushNotificationReceived', (notification) => {
      onNotification?.(
        (notification ?? {}) as unknown as Record<string, unknown>,
      )
    })
    return true
  } catch {
    return false
  }
}
