import { defineComponent, reactive, ref, type Ref } from 'vue'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

/**
 * 统一实时信号后，会话级通知不再各自建 Socket.IO 连接：
 * 工厂只负责「按 signal 名过滤 + 保持旧接口」。这里直接验证这层契约，
 * 连接生命周期由 `realtime-signal` 自己负责（另有独立实现）。
 */

const listeners = new Set<(payload: { signal: string; payload?: unknown }) => void>()
const ready = ref(false)

vi.mock('@/shared/services/realtime-signal', () => ({
  realtimeSignalReady: ready,
  subscribeRealtimeSignal: (handler: (payload: { signal: string; payload?: unknown }) => void) => {
    listeners.add(handler)
    return () => listeners.delete(handler)
  },
}))

const credentialState = reactive({
  credential: {
    access_token: 'token-1',
    expire_at: Math.floor(Date.now() / 1000) + 3600,
  },
})

vi.mock('@/shared/stores/credential', () => ({
  useCredentialStore: () => credentialState,
}))

const emitSignal = (signal: string, payload?: unknown) => {
  for (const handler of [...listeners]) handler({ signal, payload })
}

const createHarness = async (gate?: Ref<boolean>) => {
  vi.resetModules()
  const { useDocumentIndexNotificationWebSocket } = await import(
    '@/shared/hooks/use-document-index-notification-websocket'
  )
  return mount(
    defineComponent({
      setup() {
        return useDocumentIndexNotificationWebSocket(gate)
      },
      template: '<div />',
    }),
  )
}

describe('createNotificationWebSocket（统一信号版）', () => {
  beforeEach(() => {
    listeners.clear()
    ready.value = false
    credentialState.credential = {
      access_token: 'token-1',
      expire_at: Math.floor(Date.now() / 1000) + 3600,
    }
  })

  it('只把匹配 signal 的通知回调给订阅者', async () => {
    const wrapper = await createHarness()
    const received: unknown[] = []
    wrapper.vm.subscribeToNotifications((payload: unknown) => received.push(payload))

    emitSignal('agent_notification', { app_id: 'other' })
    emitSignal('document_index_notification', { document_id: 'doc-1' })

    expect(received).toEqual([{ document_id: 'doc-1' }])
  })

  it('门控关闭时不订阅（admin 上下文不建通知消费者）', async () => {
    const gate = ref(false)
    const wrapper = await createHarness(gate)
    const received: unknown[] = []
    wrapper.vm.subscribeToNotifications((payload: unknown) => received.push(payload))

    expect(listeners.size).toBe(0)
    emitSignal('document_index_notification', { document_id: 'doc-1' })
    expect(received).toEqual([])
    expect(wrapper.vm.isEnabled).toBe(false)
  })

  it('isReady 跟随统一连接的就绪状态', async () => {
    const wrapper = await createHarness()
    expect(wrapper.vm.isReady).toBe(false)
    ready.value = true
    await wrapper.vm.$nextTick()
    expect(wrapper.vm.isReady).toBe(true)
  })

  it('disconnect 后不再收到信号', async () => {
    const wrapper = await createHarness()
    const received: unknown[] = []
    wrapper.vm.subscribeToNotifications((payload: unknown) => received.push(payload))
    wrapper.vm.disconnect()

    emitSignal('document_index_notification', { document_id: 'doc-1' })
    expect(received).toEqual([])
  })

  it('重复订阅只保留最后一个回调（避免同一通知弹两次）', async () => {
    const wrapper = await createHarness()
    const first: unknown[] = []
    const second: unknown[] = []
    wrapper.vm.subscribeToNotifications((payload: unknown) => first.push(payload))
    wrapper.vm.subscribeToNotifications((payload: unknown) => second.push(payload))

    emitSignal('document_index_notification', { document_id: 'doc-1' })

    expect(first).toEqual([])
    expect(second).toEqual([{ document_id: 'doc-1' }])
  })
})
