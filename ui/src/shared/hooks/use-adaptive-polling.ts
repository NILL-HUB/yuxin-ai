/**
 * 统一自适应轮询基座（前端状态类轮询的唯一实现）。
 *
 * 背景：全仓曾有 20+ 处 `setInterval` 各自拉接口（任务胶囊 5s、任务坞 2s、
 * 移动端 run 2s、工具确认 5s、审批 30s……），页面切到后台、用户没在操作、
 * 状态没变化时都在空转打接口。2026-11-22 实测 `/assistant-agent/running-tasks`
 * 单次 8–17ms / 118B，单用户可忽略，但它是随在线数线性增长的稳定底噪。
 *
 * 本基座统一三件事（新增轮询必须用它，禁止再手写 setInterval 拉状态）：
 * 1. **页面不可见即暂停**（`document.visibilityState === 'hidden'`），回到前台立即补一次；
 * 2. **无变化自动退避**：`run` 返回 `false` 表示「这次没变化」，连续 `idleAfter`
 *    次后退避到 `idleMs`；任何变化（返回非 false）立即回到 `activeMs`；
 * 3. **可被实时事件唤醒**：`wake()` 清零退避并立即执行——配合
 *    `realtime-signal` 的推送，把「高频轮询」降级为「事件唤醒 + 低频兜底」。
 *
 * 用 `setTimeout` 递归而非 `setInterval`：单次请求慢于间隔时不会堆叠请求。
 */

import { onUnmounted } from 'vue'

import {
  onConnectionRestored,
  reportIfConnectionError,
} from '@/shared/services/connection-watchdog'

/** 返回 `false` 表示「本轮无变化」；其它返回值（含 void）按有活动处理。 */
export type AdaptivePollingTask = () => Promise<boolean | void> | boolean | void

export type AdaptivePollingOptions = {
  /** 实际拉取逻辑（保持各页面原有 load 逻辑不变） */
  run: AdaptivePollingTask
  /** 活跃间隔：默认节奏（有变化/刚被唤醒时） */
  activeMs: number
  /** 静默间隔：连续无变化后的兜底节奏，默认 `min(activeMs * 12, 60000)` */
  idleMs?: number
  /** 连续多少次「无变化」后进入静默，默认 3 */
  idleAfter?: number
  /** 页面隐藏时暂停，默认 true */
  pauseWhenHidden?: boolean
  /** start 时是否立即执行一次，默认 true */
  immediate?: boolean
}

export type AdaptivePolling = {
  start: () => void
  stop: () => void
  /** 收到实时信号/用户操作时调用：清零退避并立即刷新 */
  wake: () => void
  /** 修改节奏（如展开/收起切换） */
  setActiveMs: (ms: number) => void
  isRunning: () => boolean
}

const DEFAULT_IDLE_CAP_MS = 60_000

export const createAdaptivePolling = (options: AdaptivePollingOptions): AdaptivePolling => {
  const idleMs = Math.max(
    Number(options.idleMs ?? Math.min(options.activeMs * 12, DEFAULT_IDLE_CAP_MS)),
    options.activeMs,
  )
  const idleAfter = Math.max(1, Number(options.idleAfter ?? 3))
  const pauseWhenHidden = options.pauseWhenHidden !== false

  let activeMs = Math.max(1, Number(options.activeMs) || 1)
  let timer: ReturnType<typeof setTimeout> | null = null
  let running = false
  let inFlight = false
  let idleCount = 0
  let pendingWake = false
  let stoppedGeneration = 0

  const isHidden = () =>
    pauseWhenHidden && typeof document !== 'undefined' && document.visibilityState === 'hidden'

  const clearTimer = () => {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  const schedule = (delay: number) => {
    clearTimer()
    const generation = stoppedGeneration
    timer = setTimeout(() => {
      timer = null
      if (!running || generation !== stoppedGeneration) return
      void tick('timer')
    }, Math.max(0, delay))
  }

  const currentDelay = () => (idleCount >= idleAfter ? idleMs : activeMs)

  const tick = async (reason: 'init' | 'timer' | 'wake' | 'visible') => {
    if (!running) return
    if (inFlight) {
      // 正在拉取时不并发：记录待唤醒，本轮结束后立即补一次
      if (reason === 'wake' || reason === 'visible') pendingWake = true
      return
    }
    if (isHidden()) {
      // 隐藏时不执行也不排程：交给 visibilitychange 恢复
      return
    }
    inFlight = true
    let changed: boolean | void = true
    try {
      changed = await options.run()
    } catch (error) {
      // 拉取失败按「有活动」处理，保持原节奏重试；调用方自己决定是否提示
      console.warn('[adaptive-polling] run failed', error)
      // 连接层失败（服务端不可达）交给健康探针：它会等恢复后统一唤醒各轮询器。
      // 业务错误不上报（否则参数错误也会触发探针）。
      reportIfConnectionError(error, 'adaptive-polling')
      changed = true
    } finally {
      inFlight = false
    }
    if (!running) return
    if (pendingWake) {
      // 本轮期间收到过唤醒（如服务端信号）：立刻补一次，不再等退避
      pendingWake = false
      idleCount = 0
      void tick('wake')
      return
    }
    // 唤醒/首屏/回到前台一律视为有活动，重置退避
    if (reason === 'wake' || reason === 'init' || reason === 'visible') {
      idleCount = 0
    } else if (changed === false) {
      idleCount += 1
    } else {
      idleCount = 0
    }
    schedule(currentDelay())
  }

  const handleVisibility = () => {
    if (!running) return
    if (isHidden()) {
      clearTimer()
      return
    }
    void tick('visible')
  }

  /** 连接恢复后的唤醒订阅：探针已按队列串行执行 + 抖动，这里只需 wake 自己 */
  let offRestored: (() => void) | null = null

  const start = () => {
    if (running) return
    running = true
    stoppedGeneration += 1
    if (!offRestored) {
      offRestored = onConnectionRestored(() => {
        // 恢复后立刻补一次（等效于收到服务端信号）：把断网期间的状态差一次性追上
        if (running) wake()
      })
    }
    idleCount = 0
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleVisibility)
    }
    if (options.immediate === false) {
      schedule(activeMs)
    } else {
      void tick('init')
    }
  }

  const stop = () => {
    offRestored?.()
    offRestored = null
    if (!running) return
    running = false
    stoppedGeneration += 1
    clearTimer()
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', handleVisibility)
    }
  }

  const wake = () => {
    if (!running) return
    idleCount = 0
    clearTimer()
    if (isHidden()) return // 隐藏时立刻刷新没有意义，回前台会补
    void tick('wake')
  }

  const setActiveMs = (ms: number) => {
    const next = Math.max(1, Number(ms) || 1)
    if (next === activeMs) return
    activeMs = next
    if (running && timer !== null) {
      // 节奏变化（展开/收起）立即按新节奏重排，避免等旧间隔到点
      schedule(currentDelay())
    }
  }

  return {
    start,
    stop,
    wake,
    setActiveMs,
    isRunning: () => running,
  }
}

/** 组件内使用：自动在 onUnmounted 停止，防止页面销毁后定时器泄漏。 */
export const useAdaptivePolling = (options: AdaptivePollingOptions): AdaptivePolling => {
  const poller = createAdaptivePolling(options)
  onUnmounted(() => poller.stop())
  return poller
}
