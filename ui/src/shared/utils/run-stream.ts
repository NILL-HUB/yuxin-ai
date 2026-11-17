/**
 * run 事件流的断点重连（手动发送与自动派发共用）。
 *
 * 后端 `GET /runs/<id>/stream?after=N` 支持按原始帧下标回放；本工具负责：
 * - 维护已消费游标（跳过合成引导帧，`synthetic: true` 不计入 `after`）；
 * - 网络断开/流异常结束时查 run 状态：终态收口，否则指数退避后用新游标重连；
 * - 达到重试上限返回 `exhausted`，由调用方决定退回轮询或提示。
 *
 * 不负责「发送请求本身失败」的自动重发：run 尚未创建时重发会重复扣费/重复消息，
 * 该场景仍由用户手动重试；只要 run 已创建（拿到 run_id），断线一律可续传。
 */
import { getChatRunStatus } from '@/shared/services/assistant-agent'
import { sseGet } from '@/shared/utils/request'

export type RunStreamEvent = { event: string; data: Record<string, unknown> }

export interface RunStreamStatus {
  status?: string
}

export interface ConnectRunStreamOptions {
  runId: string
  /** 已消费的原始帧数（不含合成引导帧） */
  after?: number
  signal?: AbortSignal
  onEvent: (event: RunStreamEvent) => void
  onCursor?: (cursor: number) => void
  maxRetries?: number
  retryDelayMs?: (attempt: number) => number
  /** 自定义流地址（管理端 run 走 /admin 前缀） */
  streamUrl?: (runId: string) => string
  /** 自定义状态查询（管理端 run） */
  getStatus?: (runId: string) => Promise<RunStreamStatus | null>
}

export type RunStreamStopReason = 'finished' | 'aborted' | 'exhausted' | 'gone'

export interface RunStreamResult {
  reason: RunStreamStopReason
  cursor: number
}

const TERMINAL_STATUSES = new Set(['completed', 'failed', 'cancelled'])

/** 合成引导帧（每次订阅必发，不占原始帧游标）。 */
export const isSyntheticFrame = (event: {
  data?: unknown
}): boolean => {
  const data = (event?.data as Record<string, unknown>) || {}
  return data.synthetic === true
}

const sleep = (ms: number, signal?: AbortSignal): Promise<void> =>
  new Promise((resolve) => {
    if (signal?.aborted) {
      resolve()
      return
    }
    const cleanup = () => signal?.removeEventListener('abort', onAbort)
    const timer = setTimeout(() => {
      cleanup()
      resolve()
    }, ms)
    function onAbort() {
      clearTimeout(timer)
      cleanup()
      resolve()
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })

const defaultStreamUrl = (runId: string) =>
  `/assistant-agent/chat/runs/${encodeURIComponent(runId)}/stream`

const defaultGetStatus = async (runId: string): Promise<RunStreamStatus | null> => {
  try {
    const response = await getChatRunStatus(runId)
    return (response.data as RunStreamStatus) || null
  } catch {
    return null
  }
}

export const connectRunStream = async (
  options: ConnectRunStreamOptions,
): Promise<RunStreamResult> => {
  const maxRetries = options.maxRetries ?? 3
  const retryDelay =
    options.retryDelayMs ??
    ((attempt: number) => Math.min(1000 * 2 ** (attempt - 1), 8000))
  const streamUrl = options.streamUrl ?? defaultStreamUrl
  const getStatus = options.getStatus ?? defaultGetStatus

  let cursor = Math.max(Number(options.after) || 0, 0)
  let attempt = 0

  while (true) {
    try {
      await sseGet(
        streamUrl(options.runId),
        { params: { after: cursor }, signal: options.signal },
        (payload) => {
          const data =
            (payload as unknown as { data?: Record<string, unknown> }).data || {}
          // 合成引导帧（每次订阅必发）不占原始帧游标
          if (data.synthetic === true) return
          cursor += 1
          options.onCursor?.(cursor)
          options.onEvent(payload as unknown as RunStreamEvent)
        },
      )
    } catch {
      if (options.signal?.aborted) return { reason: 'aborted', cursor }
    }

    if (options.signal?.aborted) return { reason: 'aborted', cursor }

    const status = await getStatus(options.runId)
    if (!status) return { reason: 'gone', cursor }
    if (TERMINAL_STATUSES.has(String(status.status || ''))) {
      return { reason: 'finished', cursor }
    }
    // 流正常结束但 run 未终态（空闲超时）同样按可续接处理

    if (attempt >= maxRetries) return { reason: 'exhausted', cursor }
    attempt += 1
    await sleep(retryDelay(attempt), options.signal)
    if (options.signal?.aborted) return { reason: 'aborted', cursor }
  }
}
