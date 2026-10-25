import { afterEach, describe, expect, it, vi } from 'vitest'
import { effectScope, nextTick, ref } from 'vue'

import { useLiveElapsedSeconds } from '@/shared/hooks/use-live-elapsed-seconds'

describe('useLiveElapsedSeconds', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('starts at zero and ticks once per second while running', async () => {
    vi.useFakeTimers()
    const running = ref(false)
    const scope = effectScope()
    const seconds = scope.run(() => useLiveElapsedSeconds(running))!

    expect(seconds.value).toBe(0)

    running.value = true
    await nextTick()
    expect(seconds.value).toBe(0)

    await vi.advanceTimersByTimeAsync(3000)
    expect(seconds.value).toBe(3)

    scope.stop()
  })

  it('freezes when running turns false, and restarts from zero on the next round', async () => {
    vi.useFakeTimers()
    const running = ref(true)
    const scope = effectScope()
    const seconds = scope.run(() => useLiveElapsedSeconds(running))!

    await vi.advanceTimersByTimeAsync(5000)
    expect(seconds.value).toBe(5)

    running.value = false
    await nextTick()
    await vi.advanceTimersByTimeAsync(3000)
    expect(seconds.value).toBe(5)

    running.value = true
    await nextTick()
    expect(seconds.value).toBe(0)

    scope.stop()
  })

  it('stops its interval when the owning scope is disposed', async () => {
    vi.useFakeTimers()
    const running = ref(true)
    const scope = effectScope()
    const seconds = scope.run(() => useLiveElapsedSeconds(running))!

    await vi.advanceTimersByTimeAsync(2000)
    expect(seconds.value).toBe(2)

    scope.stop()
    expect(vi.getTimerCount()).toBe(0)
  })
})
