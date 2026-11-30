import { defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const serviceMocks = vi.hoisted(() => ({
  api: {
    get: vi.fn(),
    enqueue: vi.fn(),
    remove: vi.fn(),
    setPaused: vi.fn(),
    claim: vi.fn(),
    ack: vi.fn(),
    release: vi.fn(),
  },
}))

vi.mock('@/shared/services/chat-queue', () => ({
  chatQueueApi: serviceMocks.api,
  createChatQueueApi: vi.fn(),
}))

import { useChatQueue } from '@/shared/hooks/use-chat-queue'

const queueItem = (id: string, query: string) => ({
  id,
  conversation_id: 'conv-1',
  query,
  image_urls: [],
  device_id: null,
  reasoning_effort: '',
  created_by: 'account-1',
  created_at: '2026-11-17T00:00:00Z',
})

const snapshot = (items: ReturnType<typeof queueItem>[] = [], paused = false, running = false) => ({
  data: { items, paused, running },
})

const createHarness = (overrides: Partial<Parameters<typeof useChatQueue>[0]> = {}) => {
  const options = {
    scope: 'test',
    getConversationId: () => 'conv-1',
    isRunning: () => false,
    sendQueued: vi.fn(() => true),
    onError: vi.fn(),
    ...overrides,
  }
  const wrapper = mount(
    defineComponent({
      setup() {
        return { queue: useChatQueue(options) }
      },
      template: '<div />',
    }),
  )
  return {
    wrapper,
    queue: wrapper.vm.queue as ReturnType<typeof useChatQueue>,
    options,
  }
}

describe('useChatQueue', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    serviceMocks.api.get.mockResolvedValue(snapshot())
    serviceMocks.api.enqueue.mockResolvedValue({ data: { item: queueItem('q1', '任务') } })
    serviceMocks.api.remove.mockResolvedValue({ data: { removed: true } })
    serviceMocks.api.setPaused.mockResolvedValue({ data: { paused: true } })
    serviceMocks.api.claim.mockResolvedValue({
      data: { item: null, claim_token: '' },
    })
    serviceMocks.api.ack.mockResolvedValue({ data: { acknowledged: true } })
    serviceMocks.api.release.mockResolvedValue({ data: { released: true } })
  })

  it('refresh 同步队列、暂停与运行状态', async () => {
    serviceMocks.api.get.mockResolvedValue(
      snapshot([queueItem('q1', '先做 A')], true, true),
    )
    const { queue } = createHarness()

    await queue.refresh()

    expect(serviceMocks.api.get).toHaveBeenCalledWith('conv-1')
    expect(queue.items.value.map((item) => item.id)).toEqual(['q1'])
    expect(queue.paused.value).toBe(true)
    expect(queue.serverRunning.value).toBe(true)
  })

  it('refresh 暴露「正在执行的那条排队消息」（跨端一致）', async () => {
    // 另一端已消费第一条：服务端快照里 items 只剩 2 条，active_queue_item_id
    // 指向被消费的那条。本端据此展示「第 1 条正在执行」而不是凭空少一条。
    serviceMocks.api.get.mockResolvedValue({
      data: {
        items: [queueItem('q2', '第二条'), queueItem('q3', '第三条')],
        paused: false,
        running: true,
        active_run_id: 'run-1',
        active_queue_item_id: 'q1',
        active_queue_query: '第一条',
      },
    })
    const { queue } = createHarness()

    await queue.refresh()

    expect(queue.items.value.map((item) => item.id)).toEqual(['q2', 'q3'])
    expect(queue.activeQueueItemId.value).toBe('q1')
    expect(queue.activeQueueQuery.value).toBe('第一条')
  })

  it('enqueue 成功后刷新，队列准备中给出提示', async () => {
    const { queue, options } = createHarness({ getConversationId: () => '' })
    const ok = await queue.enqueue({ query: '任务' })
    expect(ok).toBe(false)
    expect(options.onError).toHaveBeenCalled()

    const second = createHarness()
    serviceMocks.api.get.mockResolvedValue(snapshot([queueItem('q1', '任务')]))
    await second.queue.enqueue({ query: '任务' })
    expect(serviceMocks.api.enqueue).toHaveBeenCalledWith('conv-1', {
      query: '任务',
      image_urls: [],
      audio_urls: [],
      video_urls: [],
      device_id: null,
    })
    expect(second.queue.items.value).toHaveLength(1)
  })

  it('openChoice 只在运行中接管提交', () => {
    const idle = createHarness()
    expect(idle.queue.openChoice({ query: 'x' })).toBe(false)

    const running = createHarness({ isRunning: () => true })
    expect(running.queue.openChoice({ query: 'x' })).toBe(true)
    expect(running.queue.choiceVisible.value).toBe(true)
  })

  it('chooseQueue 入队后关闭选择弹窗', async () => {
    const { queue } = createHarness({ isRunning: () => true })
    queue.openChoice({ query: '排队这条' })
    await queue.chooseQueue()
    expect(serviceMocks.api.enqueue).toHaveBeenCalled()
    expect(queue.choiceVisible.value).toBe(false)
  })

  it('consumePending 返回待发送内容并关闭弹窗（立即发送路径）', () => {
    const { queue } = createHarness({ isRunning: () => true })
    queue.openChoice({ query: '换目标', imageUrls: ['url'] })
    const pending = queue.consumePending()
    expect(pending).toEqual({ query: '换目标', imageUrls: ['url'] })
    expect(queue.choiceVisible.value).toBe(false)
    expect(queue.pendingPayload.value).toBeNull()
  })

  it('maybeDispatch 认领成功后交给入口发送并 ack', async () => {
    const item = queueItem('q1', '下一条')
    serviceMocks.api.get.mockResolvedValue(snapshot([item]))
    serviceMocks.api.claim.mockResolvedValue({
      data: { item, claim_token: 'token-1' },
    })
    const { queue, options } = createHarness()
    await queue.refresh()
    await flushPromises()

    expect(options.sendQueued).toHaveBeenCalledWith(item)
    expect(serviceMocks.api.ack).toHaveBeenCalledWith('conv-1', 'q1', 'token-1')
    expect(queue.items.value).toHaveLength(0)
  })

  it('sendQueued 失败时退回队首并提示', async () => {
    const item = queueItem('q1', '下一条')
    serviceMocks.api.get.mockResolvedValue(snapshot([item]))
    serviceMocks.api.claim.mockResolvedValue({
      data: { item, claim_token: 'token-1' },
    })
    const { queue, options } = createHarness({ sendQueued: vi.fn(() => false) })
    await queue.refresh()
    await flushPromises()

    expect(serviceMocks.api.release).toHaveBeenCalledWith('conv-1', 'q1', 'token-1')
    expect(serviceMocks.api.ack).not.toHaveBeenCalled()
    expect(options.onError).toHaveBeenCalled()
  })

  it('暂停或运行中不认领；停止后不自动续跑', async () => {
    serviceMocks.api.get.mockResolvedValue(snapshot([queueItem('q1', 'x')], true))
    const paused = createHarness()
    await paused.queue.refresh()
    await flushPromises()
    expect(serviceMocks.api.claim).not.toHaveBeenCalled()

    vi.clearAllMocks()
    serviceMocks.api.get.mockResolvedValue(snapshot([queueItem('q1', 'x')]))
    const running = createHarness({ isRunning: () => true })
    await running.queue.refresh()
    await flushPromises()
    expect(serviceMocks.api.claim).not.toHaveBeenCalled()

    vi.clearAllMocks()
    const stopped = createHarness()
    stopped.queue.notifyRoundFinished({ stoppedByUser: true })
    await flushPromises()
    expect(serviceMocks.api.claim).not.toHaveBeenCalled()
  })

  it('remove 失败时恢复本地列表', async () => {
    serviceMocks.api.get.mockResolvedValue(snapshot([queueItem('q1', 'x')]))
    const { queue, options } = createHarness()
    await queue.refresh()
    const previous = queue.items.value
    serviceMocks.api.remove.mockRejectedValue(new Error('network'))
    await queue.remove('q1')
    expect(queue.items.value).toEqual(previous)
    expect(options.onError).toHaveBeenCalled()
  })

  it('服务端派发模式不认领，并同步执行中 run', async () => {
    serviceMocks.api.get.mockResolvedValue({
      data: {
        items: [queueItem('q1', 'x')],
        paused: false,
        running: true,
        active_run_id: 'run-1',
        active_message_id: 'msg-1',
        active_frame_count: 5,
      },
    })
    const { queue } = createHarness({ enableClientDispatch: false })
    await queue.refresh()
    await flushPromises()

    expect(queue.activeRunId.value).toBe('run-1')
    expect(queue.activeMessageId.value).toBe('msg-1')
    expect(queue.activeFrameCount.value).toBe(5)
    expect(serviceMocks.api.claim).not.toHaveBeenCalled()
  })

  it('服务端派发模式下 resume 只清暂停不认领', async () => {
    const { queue } = createHarness({ enableClientDispatch: false })
    await queue.resume()
    expect(serviceMocks.api.setPaused).toHaveBeenCalledWith('conv-1', false)
    expect(serviceMocks.api.claim).not.toHaveBeenCalled()
  })

  it('resume 清除暂停并立即尝试认领', async () => {
    const item = queueItem('q1', 'x')
    serviceMocks.api.get.mockResolvedValue(snapshot([item], true))
    serviceMocks.api.claim.mockResolvedValue({
      data: { item, claim_token: 't' },
    })
    const { queue } = createHarness()
    await queue.refresh()
    await queue.resume()
    await flushPromises()
    expect(serviceMocks.api.setPaused).toHaveBeenCalledWith('conv-1', false)
    expect(serviceMocks.api.claim).toHaveBeenCalled()
  })
})
