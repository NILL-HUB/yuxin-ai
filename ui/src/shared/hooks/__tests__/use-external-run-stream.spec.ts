import { defineComponent, nextTick, ref } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const sseGetMock = vi.hoisted(() => vi.fn())
vi.mock('@/shared/utils/request', () => ({ sseGet: sseGetMock }))
vi.mock('@/shared/services/assistant-agent', () => ({
  getChatRunStatus: vi.fn(async () => ({ data: { status: 'completed' } })),
}))

import { useExternalRunStream } from '@/shared/hooks/use-external-run-stream'
import type { StreamState } from '@/shared/views/chat-stream'

const createHarness = (overrides: Record<string, unknown> = {}) => {
  const activeRunId = ref('')
  const activeMessageId = ref('')
  const ensureMessage = vi.fn(() => ({ id: 'msg-1' }))
  const onEvent = vi.fn(
    (
      _event: Record<string, unknown>,
      _message: Record<string, unknown>,
      _state: unknown,
    ) => ({ position: 1 }) as unknown as StreamState,
  )
  const onFinished = vi.fn()

  mount(
    defineComponent({
      setup() {
        useExternalRunStream({
          getConversationId: () => 'conv-1',
          isOwnStreaming: () => false,
          activeRunId,
          activeMessageId,
          ensureMessage,
          onEvent,
          onFinished,
          ...overrides,
        })
        return {}
      },
      template: '<div />',
    }),
  )

  return { activeRunId, activeMessageId, ensureMessage, onEvent, onFinished }
}

describe('useExternalRunStream', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sseGetMock.mockResolvedValue(undefined)
  })

  it('发现外部 run 后订阅 /runs/<id>/stream 并透传事件', async () => {
    const captured: { emit?: (event: unknown) => void } = {}
    sseGetMock.mockImplementation(
      (_url: string, _options: unknown, onData: (event: unknown) => void) => {
        captured.emit = onData
        return Promise.resolve()
      },
    )
    const { activeRunId, activeMessageId, ensureMessage, onEvent } =
      createHarness()

    activeRunId.value = 'run-1'
    activeMessageId.value = 'msg-1'
    await nextTick()
    await flushPromises()

    expect(ensureMessage).toHaveBeenCalledWith({
      runId: 'run-1',
      messageId: 'msg-1',
    })
    expect(sseGetMock).toHaveBeenCalledTimes(1)
    const [url, options] = sseGetMock.mock.calls[0]!
    expect(String(url)).toContain('/assistant-agent/chat/runs/run-1/stream')
    expect(options).toMatchObject({ params: { after: 0 } })

    captured.emit?.({ event: 'agent_message', data: { answer: 'hi' } })
    expect(onEvent).toHaveBeenCalledTimes(1)
    const [, message, state] = onEvent.mock.calls[0]!
    expect(message).toMatchObject({ id: 'msg-1' })
    expect(state).toMatchObject({ message_id: 'msg-1', conversation_id: 'conv-1' })
  })

  it('activeRunId 支持函数源（进入会话时探测到的活跃 run 合并进来）', async () => {
    const detected = ref('')
    createHarness({
      activeRunId: () => detected.value,
      activeMessageId: () => 'msg-9',
    })

    detected.value = 'run-detected'
    await nextTick()
    await flushPromises()

    expect(sseGetMock).toHaveBeenCalledTimes(1)
    expect(String(sseGetMock.mock.calls[0]![0])).toContain(
      '/assistant-agent/chat/runs/run-detected/stream',
    )
  })

  it('探测到的 run 尚无 message_id 时用 run 级占位继续订阅（规划阶段打开会话）', async () => {
    const ensureMessage = vi.fn(() => ({ id: 'placeholder' }))
    let refreshProbe: (() => Promise<void>) | null = null
    mount(
      defineComponent({
        setup() {
          const stream = useExternalRunStream({
            getConversationId: () => 'conv-1',
            isOwnStreaming: () => false,
            activeRunId: () => '',
            probeActiveRun: async () => ({ runId: 'run-early', messageId: '' }),
            ensureMessage,
            onEvent: () => undefined,
          })
          refreshProbe = stream.refreshProbe
          return {}
        },
        template: '<div />',
      }),
    )
    await refreshProbe!()
    await nextTick()
    await flushPromises()

    expect(ensureMessage).toHaveBeenCalledWith({
      runId: 'run-early',
      messageId: 'external-run:run-early',
    })
    expect(sseGetMock).toHaveBeenCalledTimes(1)
  })

  it('队列快照的旧 run 与探测到的活跃 run 冲突时以探测为准', async () => {
    // 实测 2026-11-23：队列里残留上一轮已完成 run，新 run 已在跑；旧实现队列优先，
    // 主面板接管到已完成的旧 run，新 run 的工作步骤看不到。
    const ensureMessage = vi.fn(() => ({ id: 'placeholder' }))
    let refreshProbe: (() => Promise<void>) | null = null
    mount(
      defineComponent({
        setup() {
          const stream = useExternalRunStream({
            getConversationId: () => 'conv-1',
            isOwnStreaming: () => false,
            activeRunId: () => 'run-old',
            activeMessageId: () => 'msg-old',
            probeActiveRun: async () => ({ runId: 'run-new', messageId: 'msg-new' }),
            ensureMessage,
            onEvent: () => undefined,
          })
          refreshProbe = stream.refreshProbe
          return {}
        },
        template: '<div />',
      }),
    )
    await refreshProbe!()
    await nextTick()
    await flushPromises()

    expect(ensureMessage).toHaveBeenCalledWith({ runId: 'run-new', messageId: 'msg-new' })
    const [url] = sseGetMock.mock.calls.at(-1)!
    expect(String(url)).toContain('/runs/run-new/stream')
  })

  it('同一 run 的快照更新不重复订阅', async () => {
    const { activeRunId, activeMessageId } = createHarness()
    activeRunId.value = 'run-1'
    activeMessageId.value = 'msg-1'
    await nextTick()
    await flushPromises()

    activeRunId.value = 'run-1'
    activeMessageId.value = 'msg-1'
    await nextTick()
    await flushPromises()

    expect(sseGetMock).toHaveBeenCalledTimes(1)
  })

  it('本端已有自己的流时不接管', async () => {
    const { activeRunId, activeMessageId, ensureMessage } = createHarness({
      isOwnStreaming: () => true,
    })
    activeRunId.value = 'run-1'
    activeMessageId.value = 'msg-1'
    await nextTick()
    await flushPromises()

    expect(ensureMessage).not.toHaveBeenCalled()
    expect(sseGetMock).not.toHaveBeenCalled()
  })

  it('拿不到占位消息时不订阅', async () => {
    const { activeRunId, activeMessageId } = createHarness({
      ensureMessage: () => null,
    })
    activeRunId.value = 'run-1'
    activeMessageId.value = 'msg-1'
    await nextTick()
    await flushPromises()

    expect(sseGetMock).not.toHaveBeenCalled()
  })
})
