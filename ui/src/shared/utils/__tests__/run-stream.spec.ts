import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  sseGet: vi.fn(),
  getChatRunStatus: vi.fn(),
}))

vi.mock('@/shared/utils/request', () => ({ sseGet: mocks.sseGet }))
vi.mock('@/shared/services/assistant-agent', () => ({
  getChatRunStatus: mocks.getChatRunStatus,
}))

import { connectRunStream } from '@/shared/utils/run-stream'

const frame = (event: string, data: Record<string, unknown> = {}) => ({
  event,
  data,
})

describe('connectRunStream', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.getChatRunStatus.mockResolvedValue({ data: { status: 'completed' } })
  })

  it('正常消费事件流并跳过合成引导帧', async () => {
    const events: Array<{ event: string }> = []
    mocks.sseGet.mockImplementation(
      async (_url: string, _options: unknown, onData: (payload: unknown) => void) => {
        onData(frame('ping', { run_id: 'run-1', synthetic: true }))
        onData(frame('agent_message', { answer: 'a' }))
        onData(frame('agent_end', {}))
      },
    )

    const result = await connectRunStream({
      runId: 'run-1',
      onEvent: (event) => events.push(event),
    })

    expect(result).toEqual({ reason: 'finished', cursor: 2 })
    expect(events.map((event) => event.event)).toEqual([
      'agent_message',
      'agent_end',
    ])
  })

  it('断线后退避重连，并使用上次游标续传', async () => {
    let call = 0
    mocks.sseGet.mockImplementation(
      async (_url: string, options: { params: { after: number } }, onData: (payload: unknown) => void) => {
        call += 1
        if (call === 1) {
          onData(frame('ping', { synthetic: true }))
          onData(frame('agent_message', { answer: 'a' }))
          throw new Error('network')
        }
        expect(options.params.after).toBe(1)
        onData(frame('ping', { synthetic: true }))
        onData(frame('agent_message', { answer: 'b' }))
      },
    )
    mocks.getChatRunStatus
      .mockResolvedValueOnce({ data: { status: 'running' } })
      .mockResolvedValueOnce({ data: { status: 'completed' } })

    const result = await connectRunStream({
      runId: 'run-1',
      onEvent: () => {},
      retryDelayMs: () => 0,
    })

    expect(result.reason).toBe('finished')
    expect(result.cursor).toBe(2)
    expect(mocks.sseGet).toHaveBeenCalledTimes(2)
  })

  it('达到重试上限返回 exhausted', async () => {
    mocks.sseGet.mockRejectedValue(new Error('network'))
    mocks.getChatRunStatus.mockResolvedValue({ data: { status: 'running' } })

    const result = await connectRunStream({
      runId: 'run-1',
      onEvent: () => {},
      maxRetries: 2,
      retryDelayMs: () => 0,
    })

    expect(result.reason).toBe('exhausted')
    expect(mocks.sseGet).toHaveBeenCalledTimes(3)
  })

  it('run 不存在返回 gone，abort 返回 aborted', async () => {
    mocks.sseGet.mockRejectedValue(new Error('network'))
    mocks.getChatRunStatus.mockResolvedValue(null)
    expect(
      (await connectRunStream({ runId: 'run-x', onEvent: () => {} })).reason,
    ).toBe('gone')

    const controller = new AbortController()
    controller.abort()
    expect(
      (
        await connectRunStream({
          runId: 'run-y',
          signal: controller.signal,
          onEvent: () => {},
        })
      ).reason,
    ).toBe('aborted')
  })
})
