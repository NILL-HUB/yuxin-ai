/**
 * 手机 App 的设备网关客户端（Socket.IO `/device` 命名空间）。
 *
 * ## 它解决什么问题
 *
 * 桌面端在 127.0.0.1 开着 HTTP bridge，服务端可以直接 POST 过去；**手机不行**——
 * Capacitor App 里没有常驻本地 HTTP 服务，云端也访问不到手机的内网地址。
 * 所以手机必须**主动外连**云端，形成一条常驻下行通道：
 *
 * ```
 * 云端 --[device_dispatch]--> 手机（本地读文件）
 * 手机 --[HTTP /desktop/gateway/result]--> 云端
 * ```
 *
 * 协议与桌面端 `desktop/device-gateway.js` 完全一致（同一服务端 handler），
 * 所以两端共用一套云端逻辑，不需要为手机单开一条链路。
 *
 * ## 为什么不放在原生侧
 *
 * 需要执行的动作是「读本机文件」（Capacitor `LocalFile` 插件）与「回传结果」，
 * 都是 JS 侧能力。用 JS 维持 socket 连接最短路径；原生侧只负责读字节。
 *
 * ## 生命周期
 *
 * - 登录后启动（`startDeviceGateway`），退出/切账号时停止；
 * - 断线自动重连（指数退避），并定期 `device_ping` 续期服务端的在线标记；
 * - 链接断开时服务端 Redis 标记 180s 后自然过期，无需显式清理。
 */

import { io, type Socket } from 'socket.io-client'

import { socketConnectionUrl, socketPath } from '@/shared/config'
import { post } from '@/shared/utils/request'
import { isNativeApp, readLocalFileChunkNative } from '@/shared/utils/native-bridge'
import { resolveMobileDeviceId } from '@/shared/utils/mobile-device-registry'

const DEVICE_NAMESPACE = '/device'
const DISPATCH_EVENT = 'device_dispatch'
const PING_EVENT = 'device_ping'
const PING_INTERVAL_MS = 30_000
const RECONNECT_DELAY_MAX_MS = 60_000
/** 单块读取大小（与桌面端 main.js 的 read_chunk 对齐） */
const READ_CHUNK_BYTES = 8 * 1024 * 1024

let socket: Socket | null = null
let pingTimer: number | null = null
let currentCredentials = ''
let reconnectAttempt = 0

type DispatchPayload = {
  request_id?: string
  purpose?: string
  payload?: Record<string, unknown>
}

/**
 * 处理一次下行请求：只支持 `/localfile`（读本机文件），其余明确回错。
 *
 * 为什么只支持这一个用途：手机端能提供的设备能力就是「读用户选中的文件」，
 * 其余（终端/GUI/浏览器/渲染）都是桌面专属。放开更多用途会让白名单失去意义。
 */
const handleDispatch = async (message: DispatchPayload): Promise<void> => {
  const requestId = String(message?.request_id || '').trim()
  if (!requestId) return
  const purpose = String(message?.purpose || '').trim()
  const payload = (message?.payload || {}) as Record<string, unknown>

  const respond = async (ok: boolean, result: unknown, error = '') => {
    try {
      await post('/desktop/gateway/result', {
        body: {
          request_id: requestId,
          ok,
          result: ok ? result : null,
          error: ok ? '' : error,
        },
      })
    } catch {
      // 回传失败无需重试：服务端等待侧会超时，属预期降级
    }
  }

  if (purpose !== '/localfile') {
    await respond(false, null, `手机端不支持该操作：${purpose}`)
    return
  }

  const op = String(payload.op || '').trim().toLowerCase()
  const uri = String(payload.uri || payload.path || '').trim()
  if (!uri) {
    await respond(false, null, '缺少文件标识')
    return
  }

  try {
    if (op === 'read_chunk') {
      const offset = Number(payload.offset || 0)
      const length = Number(payload.length || READ_CHUNK_BYTES)
      const chunk = await readLocalFileChunkNative(uri, offset, length)
      if (!chunk) {
        await respond(false, null, '读取本机文件失败')
        return
      }
      await respond(true, {
        ok: true,
        content_base64: chunk.data,
        size_bytes: chunk.size,
        chunk_bytes: chunk.bytesRead,
        eof: chunk.eof,
      })
      return
    }

    if (op === 'read') {
      // 手机端不提供「整文件读取」：GB 级文件会打爆内存。
      // 服务端对手机一律走 read_chunk（见 local_kb_storage_service 的流式读取）。
      await respond(false, null, '手机端仅支持分段读取')
      return
    }

    await respond(false, null, `手机端不支持的操作：${op}`)
  } catch (error) {
    await respond(false, null, `处理失败：${String(error)}`)
  }
}

const startPing = () => {
  stopPing()
  pingTimer = window.setInterval(() => {
    try {
      socket?.emit(PING_EVENT, { device_id: resolveMobileDeviceId() })
    } catch {
      /* 连接断开由重连逻辑处理 */
    }
  }, PING_INTERVAL_MS)
}

const stopPing = () => {
  if (pingTimer !== null) {
    window.clearInterval(pingTimer)
    pingTimer = null
  }
}

/**
 * 启动设备网关连接（仅 App 内生效，其他环境为空操作）。
 *
 * `bridgeToken` 用注册时上报的 `gateway-<deviceId>`：服务端
 * `verify_bridge_token` 校验通过即视为合法设备链路。
 */
export const startDeviceGateway = (): void => {
  if (!isNativeApp()) return

  const deviceId = resolveMobileDeviceId()
  const bridgeToken = `gateway-${deviceId}`
  const credentials = `${deviceId}:${bridgeToken}`
  if (socket && currentCredentials === credentials) {
    if (!socket.connected) socket.connect()
    return
  }

  stopDeviceGateway()
  currentCredentials = credentials
  reconnectAttempt = 0

  socket = io(`${socketConnectionUrl}${DEVICE_NAMESPACE}`, {
    path: socketPath,
    auth: { device_id: deviceId, bridge_token: bridgeToken },
    transports: ['websocket'],
    reconnection: true,
    reconnectionDelay: 1000,
    reconnectionDelayMax: RECONNECT_DELAY_MAX_MS,
    reconnectionAttempts: Infinity,
  })

  socket.on('connect', () => {
    reconnectAttempt = 0
    startPing()
  })
  socket.on('disconnect', () => stopPing())
  socket.on('connect_error', () => {
    reconnectAttempt += 1
    stopPing()
  })
  socket.on(DISPATCH_EVENT, (message: DispatchPayload) => {
    void handleDispatch(message)
  })
}

/** 停止网关连接（登出/切账号时调用）。 */
export const stopDeviceGateway = (): void => {
  stopPing()
  if (!socket) {
    currentCredentials = ''
    return
  }
  try {
    socket.disconnect()
  } catch {
    /* 忽略 */
  }
  socket = null
  currentCredentials = ''
}
