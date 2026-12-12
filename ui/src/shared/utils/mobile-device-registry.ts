/**
 * 手机 App 的设备注册（Capacitor Android）。
 *
 * ## 为什么手机也要注册成「设备」
 *
 * 服务端要把请求下发到手机上执行，必须先知道「这台手机是谁、在不在线」。
 * 桌面端通过 `device-registry.js` 注册（带本机 HTTP bridge 地址与 token）；
 * 手机没有本地 HTTP 服务，只能注册成**网关型设备**：
 * `bridge_origin` 传占位值 `gateway://device`，服务端据此判定
 * 「有设备记录但不可直连」，从而改走 Socket.IO 设备网关下发。
 *
 * 单一权威：占位值由后端 `desktop_device_service.is_gateway_origin()` 识别，
 * 前端不自行判断可用性（避免两端各写一套规则）。
 *
 * ## 边界
 *
 * - 只在 App 内调用；Web/桌面端不注册（它们已有各自的设备身份）；
 * - 失败静默：注册不上只影响「服务端主动下发本机文件」，不影响普通对话；
 * - 幂等：后端按 (account_id, device_id) UPSERT。
 */

import { post } from '@/shared/utils/request'
import { isNativeApp } from '@/shared/utils/native-bridge'

/** 网关型设备的占位 bridge origin（与后端 `GATEWAY_BRIDGE_ORIGIN` 对齐）。 */
export const GATEWAY_BRIDGE_ORIGIN = 'gateway://device'

const DEVICE_ID_STORAGE_KEY = 'yujianwo-mobile-device-id'

/**
 * 取本机稳定 device_id（首次生成后持久化）。
 *
 * 为什么不能每次随机：设备身份要跨重启稳定，否则服务端会累积大量孤儿设备，
 * 会话绑定也会因为「设备换了」而失效。
 */
export const resolveMobileDeviceId = (): string => {
  const existing = String(localStorage.getItem(DEVICE_ID_STORAGE_KEY) || '').trim()
  if (existing) return existing

  // 用随机 UUID 而非硬件标识：Android 10+ 不允许读 IMEI/序列号，
  // 且设备标识属于隐私数据，随机 UUID 已足够唯一。
  let generated = ''
  try {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      generated = crypto.randomUUID()
    }
  } catch {
    generated = ''
  }
  if (!generated) {
    // 兜底：时间戳 + 随机数（仅在缺 crypto.randomUUID 的老 WebView 上用）
    generated = `m-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
  }
  localStorage.setItem(DEVICE_ID_STORAGE_KEY, generated)
  return generated
}

/** 手机端设备信息（注册时上报，供「我的设备」列表展示）。 */
const collectMobileDeviceInfo = (): {
  name: string
  platform: string
  os_name: string
  os_version: string
  arch: string
} => {
  const ua = typeof navigator !== 'undefined' ? navigator.userAgent : ''
  const androidMatch = /Android\s+([\d.]+)/i.exec(ua)
  const iosMatch = /(?:iPhone|CPU) OS\s+([\d_]+)/i.exec(ua)
  const isAndroid = /Android/i.test(ua)
  const isIos = /iPhone|iPad|iPod/i.test(ua)
  return {
    name: '手机（钰见我 App）',
    // 用 android/ios 而不是笼统的 mobile：展示层能直接映射语义标签，
    // 未来 iOS 版也不会被标成未知平台。
    platform: isAndroid ? 'android' : isIos ? 'ios' : 'mobile',
    // 字段名必须是后端契约的 snake_case；此前写成 osName/osVersion，
    // 后端读 os_name/os_version 得到空串，导致「我的设备」显示未知平台
    // （2026-12-12 用户反馈；与桌面端 2026-11-24 的 camel/snake 事故同源）。
    os_name: isAndroid ? 'Android' : isIos ? 'iOS' : '',
    os_version: androidMatch
      ? androidMatch[1]
      : iosMatch
        ? iosMatch[1].replace(/_/g, '.')
        : '',
    arch: /arm64|aarch64/i.test(ua)
      ? 'arm64'
      : /x86_64|amd64/i.test(ua)
        ? 'x64'
        : '',
  }
}

/**
 * 把当前手机注册为网关型设备。返回 `{ok, deviceId}`。
 *
 * 只在 App 内执行；其他环境直接返回 ok=false（调用方忽略即可）。
 */
export const registerMobileDevice = async (): Promise<{ ok: boolean; deviceId: string }> => {
  if (!isNativeApp()) return { ok: false, deviceId: '' }

  const deviceId = resolveMobileDeviceId()
  const info = collectMobileDeviceInfo()
  try {
    await post('/desktop/devices/register', {
      body: {
        device_id: deviceId,
        // 占位：手机没有本地 HTTP 服务，服务端据此改走设备网关
        bridge_origin: GATEWAY_BRIDGE_ORIGIN,
        // gateway 型设备的 token 不用于 HTTP 鉴权，但字段必填；用 device_id 派生
        bridge_token: `gateway-${deviceId}`,
        ...info,
      },
    })
    return { ok: true, deviceId }
  } catch {
    // 注册失败不阻断对话：只是「服务端无法主动读本机文件」这一能力暂不可用
    return { ok: false, deviceId }
  }
}
