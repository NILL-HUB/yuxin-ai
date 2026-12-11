/**
 * 连接健康探针（断网 / 服务端不可达 → 恢复后自动重连并拉流刷新）。
 *
 * ## 为什么需要它（2026-12-10）
 *
 * 实测：实时 Socket.IO 只重试 5 次（约 10–20 秒）就**彻底放弃**，且没有
 * `reconnect_failed` 处理；断网 30 秒后恢复，连接不再回来（Playwright 实测：
 * 「未重连（连接已放弃）」）。对话流续传也只有 3 次（约 7 秒）。
 * 结果：长时间断网再回来，应用只能靠低频轮询慢慢追上，"实时"能力实际已死。
 *
 * ## 三条硬约束（产品要求）
 *
 * 1. **只在应用开启且处于前台时探测**——客户端挂在后台/最小化时不烧用户资源；
 *    回到前台说明用户要看状态了，探针才工作。
 * 2. 检测到失败后**一直定期探测直到恢复**（无限次，指数退避封顶）。
 * 3. **恢复动作必须排队 + 抖动**——服务器刚恢复时若有大量在线用户，
 *    同时探测成功并同时拉流，会把刚起来的服务再打挂（惊群效应）。
 *    因此恢复广播是**串行队列**：整体前置随机延迟 + 每个动作之间随机间隔。
 *
 * ## 谁能上报失败
 *
 * 单一入口 `reportConnectionFailure(source)`，由各通道在**确认是连接层失败**时调用：
 * - `realtime-signal`：socket `disconnect` / `connect_error` / `reconnect_failed`
 * - `request`：`fetch` 抛网络错误（`TypeError: Failed to fetch` 等）
 * - `use-adaptive-polling`：轮询请求失败
 * - 对话流：`connectRunStream` 续传耗尽
 *
 * 业务错误（4xx/5xx 带业务码）**不算**连接失败，不上报——否则参数错误也会触发探针。
 *
 * ## 为什么用 `/ping` 而不是 `/health`
 *
 * `/health` 会探 DB/Redis（实测约 1.05s）；`/ping` 是纯内存 `{pong}`（实测 3–4ms）。
 * 探针要在断网恢复的瞬间高频尝试，必须用最轻的端点。
 */

import { apiPrefix } from '@/shared/config'
import { isNativeApp } from '@/shared/utils/native-bridge'

/** 探针目标：最轻的存活检查（不走 DB） */
const PROBE_PATH = '/ping'
/** 单次探测超时（ping 正常 3–4ms，3 秒足够覆盖弱网） */
const PROBE_TIMEOUT_MS = 3_000
/** 首次探测延迟基准（给服务端一点恢复时间，别刚断就狂探） */
const PROBE_BASE_DELAY_MS = 2_000
/** 退避上限 */
const PROBE_MAX_DELAY_MS = 30_000
/** 退避抖动比例：±35%，避免所有客户端同一秒探测 */
const PROBE_JITTER_RATIO = 0.35
/**
 * 恢复广播的整体前置延迟区间（毫秒）。
 * 探测成功 ≠ 服务端已就绪：刚恢复时通常还有排队请求在跑，
 * 这里再随机等 0.3–2.5 秒，把不同客户端错开。
 */
const RESTORE_LEAD_JITTER_MS: [number, number] = [300, 2_500]
/** 恢复动作之间的串行间隔区间（毫秒）：队列逐个执行，避免同一客户端瞬间打满 */
const RESTORE_STEP_JITTER_MS: [number, number] = [120, 600]

type RestoreHandler = () => void | Promise<void>

/** 探针状态：idle=正常（不探测）；pending=已检测到故障，正在探测 */
type WatchdogState = 'idle' | 'pending'

let state: WatchdogState = 'idle'
let probeTimer: ReturnType<typeof setTimeout> | null = null
let probeAttempt = 0
/** 恢复广播进行中：期间新的失败上报不再启动新一轮（socket 重连本身会短暂失败） */
let restoring = false
/** 最近一次上报的失败来源（排障用） */
let lastFailureSource = ''
let lastFailureAt = 0
const restoreHandlers = new Set<RestoreHandler>()

/** 前台判定原始来源（Capacitor appStateChange 写入；Web/桌面用 visibilityState） */
let nativeForeground = true
let nativeListenerBound = false

const randomBetween = ([min, max]: [number, number]) =>
  Math.round(min + Math.random() * (max - min))

const sleep = (ms: number) =>
  new Promise<void>((resolve) => {
    setTimeout(resolve, ms)
  })

/**
 * 应用是否处于前台（用户正在使用）。
 *
 * - **手机 App**：Capacitor 的 `onPause` 只通知插件、**不暂停 WebView**
 *   （见 `BridgeActivity.onPause`），所以 `visibilityState` 切后台后可能一直是
 *   `visible`，不能作为前台判据。必须用 App 插件的 `appStateChange`。
 * - **桌面客户端 / 浏览器**：窗口最小化或标签页切走时 `visibilityState === 'hidden'`，
 *   与用户「挂在后台」的语义一致。
 */
export const isAppForeground = (): boolean => {
  if (isNativeApp()) return nativeForeground
  if (typeof document === 'undefined') return true
  return document.visibilityState === 'visible'
}

/** 绑定手机端前后台监听（幂等）。 */
const bindNativeForegroundListener = async (): Promise<void> => {
  if (nativeListenerBound || !isNativeApp()) return
  nativeListenerBound = true
  try {
    const { App } = await import('@capacitor/app')
    await App.addListener('appStateChange', ({ isActive }) => {
      nativeForeground = Boolean(isActive)
      // 回到前台且仍在等恢复 → 立即探一次（用户要看状态了）
      // 回前台：带抖动补探（大量用户同时切回 App 时不要同一秒探测）
      if (nativeForeground && state === 'pending') {
        scheduleProbe(randomBetween([0, 800]), 'app-resume')
      }
    })
  } catch {
    // 插件不可用：保持默认 true（Web/桌面路径不受影响）
    nativeForeground = true
  }
}

/**
 * 启动探针（绑定前后台监听 + 可见性监听）。由 App.vue 挂载时调用一次。
 *
 * 为什么需要显式启动：探针要感知「用户回到前台」，这需要全局事件监听；
 * 若放在上报时惰性绑定，第一次断网可能正好在后台，监听就漏了。
 */
export const startConnectionWatchdog = (): void => {
  void bindNativeForegroundListener()

  if (typeof document === 'undefined') return
  document.addEventListener('visibilitychange', () => {
    if (!isAwaitingRecovery()) return
    if (document.visibilityState === 'visible') {
      // 回到前台：立即补探（带抖动，避免所有客户同秒探测）
      scheduleProbe(randomBetween([0, 800]), 'visibility')
    } else {
      // 转后台：停止排程（后台不烧资源）。恢复后回到前台会立即补探。
      clearProbeTimer()
    }
  })
}

const clearProbeTimer = () => {
  if (probeTimer !== null) {
    clearTimeout(probeTimer)
    probeTimer = null
  }
}

/** 第 `attempt` 次探测前的等待（指数退避 + 抖动）。 */
const probeDelay = (attempt: number): number => {
  const base = Math.min(PROBE_BASE_DELAY_MS * 2 ** Math.max(0, attempt - 1), PROBE_MAX_DELAY_MS)
  const jitter = base * PROBE_JITTER_RATIO
  return Math.max(200, Math.round(base - jitter + Math.random() * jitter * 2))
}

/** 单次探测：命中 `/ping` 即认为服务端可达。任何异常都算未恢复。 */
const probeOnce = async (): Promise<boolean> => {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), PROBE_TIMEOUT_MS)
  try {
    const response = await fetch(`${apiPrefix}${PROBE_PATH}`, {
      method: 'GET',
      cache: 'no-store',
      signal: controller.signal,
      // 不带凭证：/ping 免鉴权，且探测不应触发登录态相关副作用
    })
    return response.ok
  } catch {
    return false
  } finally {
    clearTimeout(timer)
  }
}

const scheduleProbe = (delay: number, reason: string) => {
  clearProbeTimer()
  probeTimer = setTimeout(() => {
    probeTimer = null
    void runProbe(reason)
  }, Math.max(0, delay))
}

const runProbe = async (reason: string) => {
  if (state !== 'pending') return
  // 后台不探测：等回到前台由 visibilitychange / appStateChange 唤醒
  if (!isAppForeground()) return

  probeAttempt += 1
  const alive = await probeOnce()
  if (alive) {
    await broadcastRestored()
    return
  }
  if (state !== 'pending') return
  // 日志带「触发原因 + 首个失败来源」：排障时能区分是 socket 断了还是 HTTP 全挂
  console.info(
    `[connection-watchdog] 第 ${probeAttempt} 次探测仍未恢复` +
      `（reason=${reason} source=${lastConnectionFailure().source || '-'}）`,
  )
  scheduleProbe(probeDelay(probeAttempt), reason)
}

/**
 * 广播「连接已恢复」：**串行队列 + 抖动**。
 *
 * 顺序按注册顺序（各模块按依赖从轻到重注册：先重连 socket，再唤醒轮询，
 * 最后重接管进行中的 run）。每个动作等上一个完成再执行，中间插入随机间隔，
 * 避免服务器刚恢复就被同一客户端的一串请求打满，也避免多客户端同秒拉流。
 */
const broadcastRestored = async () => {
  if (restoring) return
  restoring = true
  const handlers = [...restoreHandlers]
  state = 'idle'
  probeAttempt = 0

  try {
    // 前置随机延迟：探测成功只是「服务端能响应」，此时可能仍有一批排队请求
    await sleep(randomBetween(RESTORE_LEAD_JITTER_MS))
    for (const handler of handlers) {
      try {
        await handler()
      } catch (error) {
        console.warn('[connection-watchdog] 恢复动作失败（继续后续）', error)
      }
      await sleep(randomBetween(RESTORE_STEP_JITTER_MS))
    }
  } finally {
    restoring = false
  }
}

/**
 * 上报一次连接层失败（幂等：已在探测中不重复启动）。
 *
 * 调用方必须是「确认连不上服务端」的场景（socket 断开、fetch 网络错误）；
 * 业务错误码（余额不足、参数非法等）不得上报。
 */
export const reportConnectionFailure = (source = ''): void => {
  lastFailureSource = source || lastFailureSource
  lastFailureAt = Date.now()

  // 恢复广播期间忽略：socket 重连过程会短暂 connect_error，不该打断刷新队列
  if (restoring) return
  if (state === 'pending') return

  state = 'pending'
  probeAttempt = 0
  console.info(`[connection-watchdog] 检测到连接失败（${source}），开始探测恢复`)

  // 后台不探测：保留 pending 状态，回前台再开始（省资源）
  if (!isAppForeground()) return
  scheduleProbe(probeDelay(1), 'failure')
}

/**
 * 注册「恢复后要做的事」。返回取消函数。
 *
 * 处理器应**尽量轻**且幂等：恢复广播可能因再次断网而重复触发。
 * 重活（全量刷新）请交给各页面已有的轮询 `wake()`，不要在这里直接拉全量。
 */
export const onConnectionRestored = (handler: RestoreHandler): (() => void) => {
  restoreHandlers.add(handler)
  return () => {
    restoreHandlers.delete(handler)
  }
}

/** 调试/测试用：当前是否在等恢复。 */
export const isAwaitingRecovery = (): boolean => state === 'pending'

/** 调试/测试用：最近一次失败来源与时间（排障日志用）。 */
export const lastConnectionFailure = (): { source: string; at: number } => ({
  source: lastFailureSource,
  at: lastFailureAt,
})

/** 仅测试用：重置模块内部状态（避免用例间串味）。 */
export const __resetConnectionWatchdog = (): void => {
  clearProbeTimer()
  state = 'idle'
  probeAttempt = 0
  restoring = false
  lastFailureSource = ''
  lastFailureAt = 0
  restoreHandlers.clear()
  nativeForeground = true
}

/**
 * 判断一个异常是否属于「连接层失败」（服务端不可达），而非业务错误。
 *
 * 口径（宁窄勿宽）：
 * - `fetch` 在网络层失败时抛 `TypeError`（`Failed to fetch` / `Load failed`）
 * - 主动取消（AbortError）**不算**：那是用户点停止
 * - 请求超时**不算**：服务端可能只是慢（且已有独立超时提示）
 * - 4xx/5xx 业务错误**不算**：服务端明确回了业务码，说明连接是通的
 */
export const isConnectionLevelError = (error: unknown): boolean => {
  if (!error) return false
  if (error instanceof DOMException) return false
  if (error instanceof TypeError) return true
  const message = String((error as { message?: string })?.message || '')
  return /failed to fetch|networkerror|load failed|network request failed|err_connection|err_network/i.test(
    message,
  )
}

/** 连接层失败时上报；返回是否判定为连接层失败（调用方可据此决定提示文案）。 */
export const reportIfConnectionError = (error: unknown, source = ''): boolean => {
  if (!isConnectionLevelError(error)) return false
  reportConnectionFailure(source)
  return true
}
