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

/**
 * 本机文件桥（Android 自定义插件 `LocalFile`）。
 *
 * 存在的理由：Web 在 App 的 WebView 里同样拿不到 `File` 的真实路径（安全模型一致），
 * 而对话附件要支持「几个 G 的本机视频/PPT 不上传、由服务端按需读字节」，
 * 就必须有真实路径或可读标识。桌面端对应能力是 Electron 的
 * `webUtils.getPathForFile()`；这是它在 Android 上的等价物。
 *
 * 与桌面端的差异（重要）：
 * - Android 10+ 的 Scoped Storage 下，很多文件只有 `content://` URI、**没有稳定路径**；
 *   这类文件由 App 侧读字节（`readLocalFileChunkNative`），服务端不直读路径。
 * - 因此返回值里带 `needsUpload`：为 true 时调用方应走上传链路而不是 `local://`。
 */
export type LocalFileInfo = {
  /** 原始 URI（content:// 或 file://） */
  uri: string
  /** 真实路径；空串表示拿不到（只能由 App 读字节） */
  path: string
  /** 文件名 */
  name: string
  /** 文件大小（字节）；-1 表示未知 */
  size: number
  /** true = 没有稳定路径，需要 App 读字节上传，而不是让服务端直读 */
  needsUpload: boolean
}

type LocalFilePluginApi = {
  resolvePath: (options: { uri: string }) => Promise<LocalFileInfo>
  readChunk: (options: {
    uri: string
    offset: number
    length: number
  }) => Promise<{ data: string; bytesRead: number; size: number; eof: boolean }>
}

/**
 * 取 Android 侧的文件信息（URI / 路径 / 大小）。
 *
 * `uri` 由调用方提供：Android WebView 的 `File` 对象没有 path，但选择器事件里
 * 能拿到 `content://` URI（由宿主在 `input[type=file]` 的 change 事件里读取）。
 * 拿不到插件（Web/桌面）时返回 null，调用方走原有链路。
 */
export const resolveLocalFileInfo = async (
  uri: string,
): Promise<LocalFileInfo | null> => {
  if (!uri || !hasPlugin('LocalFile')) return null
  try {
    const { registerPlugin } = await import('@capacitor/core')
    const plugin = registerPlugin<LocalFilePluginApi>('LocalFile')
    return await plugin.resolvePath({ uri })
  } catch {
    return null
  }
}

/** App 侧读一段文件字节（base64）。用于没有稳定路径的 content:// 文件。 */
export const readLocalFileChunkNative = async (
  uri: string,
  offset: number,
  length: number,
): Promise<{ data: string; bytesRead: number; size: number; eof: boolean } | null> => {
  if (!uri || !hasPlugin('LocalFile')) return null
  try {
    const { registerPlugin } = await import('@capacitor/core')
    const plugin = registerPlugin<LocalFilePluginApi>('LocalFile')
    return await plugin.readChunk({ uri, offset, length })
  } catch {
    return null
  }
}
