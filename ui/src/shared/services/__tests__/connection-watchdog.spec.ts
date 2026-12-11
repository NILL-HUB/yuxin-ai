/**
 * 连接健康探针（2026-12-10）。
 *
 * 守四条产品约束：
 * 1. **只在应用前台时探测**：后台挂着不烧用户资源；
 * 2. 检测到失败后**一直定期探测**（无限次，指数退避封顶）；
 * 3. 恢复后按**串行队列 + 抖动**广播（防服务器刚恢复被大量客户端拉爆）；
 * 4. 业务错误 / 用户取消 / 超时 **不算**连接失败，不启动探针。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  isNativeApp: vi.fn(() => false),
}))

vi.mock('@/shared/utils/native-bridge', () => ({
  isNativeApp: mocks.isNativeApp,
}))

vi.mock('@/shared/config', () => ({
  apiPrefix: 'http://api.test',
}))

const flushPromises = async () => {
  await vi.advanceTimersByTimeAsync(0)
}

describe('connection-watchdog', () => {
  let mod: typeof import('../connection-watchdog')

  beforeEach(async () => {
    vi.resetModules()
    vi.clearAllMocks()
    mocks.isNativeApp.mockReturnValue(false)
    mod = await import('../connection-watchdog')
    mod.__resetConnectionWatchdog()
    vi.useFakeTimers()
    // 默认前台
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'visible',
    })
  })

  afterEach(() => {
    mod.__resetConnectionWatchdog()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('报告失败后开始探测，命中 /ping 即广播恢复（只广播一次）', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true })
    vi.stubGlobal('fetch', fetchMock)
    const restored = vi.fn()
    mod.onConnectionRestored(restored)

    mod.reportConnectionFailure('test')
    expect(mod.isAwaitingRecovery()).toBe(true)

    // 首次探测基准 2s（±35% 抖动）+ 恢复广播前置抖动（0.3–2.5s）
    await vi.advanceTimersByTimeAsync(8000)
    await flushPromises()

    expect(fetchMock).toHaveBeenCalled()
    expect(String(fetchMock.mock.calls[0]![0])).toContain('/ping')
    expect(restored).toHaveBeenCalledTimes(1)
    expect(mod.isAwaitingRecovery()).toBe(false)
  })

  it('探测失败会继续退避重试（不是只试一次）', async () => {
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValue({ ok: true })
    vi.stubGlobal('fetch', fetchMock)
    const restored = vi.fn()
    mod.onConnectionRestored(restored)

    mod.reportConnectionFailure('test')
    // 连续推进 60s，覆盖 2s / 4s / 8s 三次退避
    await vi.advanceTimersByTimeAsync(60_000)
    await flushPromises()

    expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(3)
    expect(restored).toHaveBeenCalledTimes(1)
  })

  it('后台（页面不可见）不探测；回到前台立即补探', async () => {
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'hidden',
    })
    const fetchMock = vi.fn().mockResolvedValue({ ok: true })
    vi.stubGlobal('fetch', fetchMock)
    mod.startConnectionWatchdog()

    mod.reportConnectionFailure('test')
    // 后台：等 10 秒也不应探测
    await vi.advanceTimersByTimeAsync(10_000)
    await flushPromises()
    expect(fetchMock).not.toHaveBeenCalled()
    // 仍在等恢复（状态保留，回前台继续）
    expect(mod.isAwaitingRecovery()).toBe(true)

    // 回到前台
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'visible',
    })
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(1500)
    await flushPromises()

    expect(fetchMock).toHaveBeenCalled()
    expect(mod.isAwaitingRecovery()).toBe(false)
  })

  it('恢复广播是串行的：前一个动作完成后才执行下一个', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true }))
    const order: string[] = []
    mod.onConnectionRestored(async () => {
      order.push('first-start')
      await new Promise((resolve) => setTimeout(resolve, 100))
      order.push('first-end')
    })
    mod.onConnectionRestored(() => {
      order.push('second')
    })

    mod.reportConnectionFailure('test')
    await vi.advanceTimersByTimeAsync(6000)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(2000)
    await flushPromises()

    // 不能出现 second 抢在 first-end 之前
    expect(order.indexOf('second')).toBeGreaterThan(order.indexOf('first-end'))
  })

  it('重复上报不会启动第二轮探测', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: false })
    vi.stubGlobal('fetch', fetchMock)

    mod.reportConnectionFailure('a')
    mod.reportConnectionFailure('b')
    mod.reportConnectionFailure('c')
    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()

    // 只探测一次（若重复启动会有多路并发探测）
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('业务错误不算连接失败（不启动探针）', async () => {
    const businessError = new Error('余额不足')
    expect(mod.isConnectionLevelError(businessError)).toBe(false)

    const networkError = new TypeError('Failed to fetch')
    expect(mod.isConnectionLevelError(networkError)).toBe(true)

    const abortError = new DOMException('aborted', 'AbortError')
    expect(mod.isConnectionLevelError(abortError)).toBe(false)

    expect(mod.reportIfConnectionError(businessError, 'test')).toBe(false)
    expect(mod.isAwaitingRecovery()).toBe(false)
    expect(mod.reportIfConnectionError(networkError, 'test')).toBe(true)
    expect(mod.isAwaitingRecovery()).toBe(true)
  })

  it('探测请求带超时，且不携带业务副作用（no-store）', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true })
    vi.stubGlobal('fetch', fetchMock)
    mod.reportConnectionFailure('test')
    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()

    const init = fetchMock.mock.calls[0]![1] as RequestInit
    expect(init.cache).toBe('no-store')
    expect(init.signal).toBeDefined()
  })
})
