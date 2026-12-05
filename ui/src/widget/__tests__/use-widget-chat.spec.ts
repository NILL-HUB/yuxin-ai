import { ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  chat: vi.fn(),
  stop: vi.fn(async () => {}),
  loadMessages: vi.fn(async () => {}),
  messages: [] as unknown[],
  // 换端接管：会话 active-run 探测、run 状态（query 回填依赖它）、run 流回放
  activeRun: vi.fn(async (): Promise<{ runId: string; messageId: string } | null> => null),
  runStatus: vi.fn(async () => ({ data: { query: '' } })),
  runStream: vi.fn(async () => {}),
}))

vi.mock('@/shared/hooks/use-assistant-agent', () => ({
  useAssistantAgentChat: () => ({ loading: ref(false), handleAssistantAgentChat: mocks.chat }),
  useStopAssistantAgentChat: () => ({ handleStopAssistantAgentChat: mocks.stop }),
}))

vi.mock('@/shared/hooks/use-conversation', () => ({
  useGetConversationMessagesWithPage: () => ({
    loading: ref(false),
    messages: ref(mocks.messages),
    loadConversationMessagesWithPage: mocks.loadMessages,
  }),
}))

// 接管链路的外部依赖替身化：只验组件自己组装的消息内容
vi.mock('@/shared/utils/active-run', () => ({
  probeConversationActiveRun: mocks.activeRun,
}))

vi.mock('@/shared/utils/run-stream', () => ({
  connectRunStream: mocks.runStream,
}))

vi.mock('@/shared/services/assistant-agent', () => ({
  getConversationActiveRun: vi.fn(),
  getChatRunStatus: mocks.runStatus,
  stopChatRun: vi.fn(),
}))

import { useWidgetChat } from '@/widget/use-widget-chat'

describe('useWidgetChat.send', () => {
  beforeEach(() => {
    mocks.messages = []
    mocks.chat.mockImplementation(async () => {})
    mocks.loadMessages.mockImplementation(async () => {})
  })

  it('新会话携带本机 device id 与图片', async () => {
    const chat = useWidgetChat()

    await chat.send('看看这张图', 'dev-local', ['https://cdn/a.png'])

    const args = mocks.chat.mock.calls[0]
    expect(args[0]).toBe('看看这张图')
    expect(args[1]).toEqual(['https://cdn/a.png'])
    expect(args[5]).toBe('dev-local')
    expect(args[6]).toBe(true)
  })

  it('纯图片消息（无文字）也能发送', async () => {
    const chat = useWidgetChat()

    await chat.send('', 'dev-local', ['https://cdn/a.png'])

    expect(mocks.chat).toHaveBeenCalledTimes(1)
    expect(mocks.chat.mock.calls[0][1]).toEqual(['https://cdn/a.png'])
  })

  it('已有会话缺省不传 device id（保持服务端绑定）', async () => {
    const chat = useWidgetChat()
    await chat.loadHistory('conv-1')

    await chat.send('继续上次的话题', 'dev-local')

    const args = mocks.chat.mock.calls[0]
    expect(args[2]).toBe('conv-1')
    expect(args[5]).toBeUndefined()
    expect(args[6]).toBe(false)
  })
})

describe('useWidgetChat 换端接管进行中的 run', () => {
  // 用挂起的 run 流：真实场景里流会一直开着直到 run 结束，若立即 resolve，
  // finally 会把 loading 复位、并 loadHistory 覆盖占位，测不到「接管中」的形态。
  let releaseStream: (() => void) | null = null

  beforeEach(() => {
    mocks.messages = []
    mocks.loadMessages.mockImplementation(async () => {})
    mocks.activeRun.mockReset()
    mocks.runStatus.mockReset()
    mocks.runStream.mockReset()
    releaseStream = null
    mocks.runStream.mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          releaseStream = resolve
        }),
    )
  })

  it('历史里没有这条消息时，新建占位并补回用户原始提问', async () => {
    mocks.activeRun.mockImplementation(async () => ({ runId: 'run-1', messageId: 'msg-1' }))
    mocks.runStatus.mockImplementation(async () => ({ data: { query: '帮我处理周报' } }))

    const chat = useWidgetChat()
    await chat.loadHistory('conv-1')
    await vi.waitFor(() => {
      expect(mocks.runStream).toHaveBeenCalled()
    })
    // 等 query 回填这个 await 完成
    await vi.waitFor(() => {
      const hit = chat.displayMessages.value.find((item) => String(item.id) === 'msg-1')
      expect(hit?.query).toBe('帮我处理周报')
    })

    const target = chat.displayMessages.value.find((item) => String(item.id) === 'msg-1')
    expect(target).toBeTruthy()
    // 回归守卫：这里曾恒为空串，组件里只剩一条没有提问的助手卡
    expect(target?.query).toBe('帮我处理周报')
    expect(target?.loading).toBe(true)
    // 回放从 0 开始（本端没消费过任何帧）
    expect(mocks.runStream.mock.calls[0][0]).toMatchObject({ runId: 'run-1', after: 0 })
    releaseStream?.()
  })

  it('历史里已有这条消息时清空旧进度并复用该条（不新建占位）', async () => {
    mocks.messages = [{ id: 'msg-1', query: '已有提问', answer: '已落库片段', agent_thoughts: [{ id: 'old' }] }]
    mocks.activeRun.mockImplementation(async () => ({ runId: 'run-1', messageId: 'msg-1' }))

    const chat = useWidgetChat()
    await chat.loadHistory('conv-1')
    await vi.waitFor(() => {
      expect(mocks.runStream).toHaveBeenCalled()
    })

    const rows = chat.displayMessages.value.filter((item) => String(item.id) === 'msg-1')
    expect(rows).toHaveLength(1)
    expect(rows[0].agent_thoughts).toEqual([])
    expect(rows[0].loading).toBe(true)
    // 已有消息不重复请求 run 状态（提问已在历史里）
    expect(mocks.runStatus).not.toHaveBeenCalled()
    releaseStream?.()
  })
})

describe('组件侧 agent_progress 兜底必须覆盖「接管 run」路径', () => {
  /**
   * ## 为什么单独测这条
   *
   * 2026-11-23 GUI 实测：组件收到 SSE 的 `agent_progress`（6 条）却没有任何进度卡，
   * 而同一事件在主面板正常渲染。为此在**新发消息**路径加了
   * `ensureProgressThought` 兜底（见 use-widget-chat.ts 注释）。
   *
   * 但**换端接管进行中的 run**（`loadHistory` → `connectRunStream`）是另一条
   * 独立的事件消费路径，当时没有同步加兜底 → 换端接管时进度卡仍可能丢失。
   *
   * 本测试锁定：两条路径都必须把 `agent_progress` 写进 `agent_thoughts`。
   */
  let releaseStream: (() => void) | null = null

  beforeEach(() => {
    mocks.messages = []
    mocks.loadMessages.mockImplementation(async () => {})
    mocks.activeRun.mockReset()
    mocks.runStatus.mockReset()
    mocks.runStream.mockReset()
    releaseStream = null
    // 捕获 onEvent 回调，手动喂一帧 agent_progress
    mocks.runStream.mockImplementation(
      (opts: { onEvent?: (event: unknown) => void }) => {
        releaseStream = () => {}
        // 喂一帧进度事件（模拟服务端回放的帧）
        opts.onEvent?.({
          event: 'agent_progress',
          data: {
            id: 'evt-1',
            thought: '正在检索',
            tool_input: {
              progress: {
                stage: 'search',
                status: 'running',
                event_id: 'evt-1',
                tool_label: '网页搜索',
              },
            },
          },
        })
        return Promise.resolve()
      },
    )
  })

  it('接管 run 时 agent_progress 进入 agent_thoughts', async () => {
    mocks.messages = [{ id: 'msg-1', query: '已有提问', agent_thoughts: [] }]
    mocks.activeRun.mockImplementation(async () => ({ runId: 'run-1', messageId: 'msg-1' }))

    const chat = useWidgetChat()
    await chat.loadHistory('conv-1')
    await vi.waitFor(() => {
      expect(mocks.runStream).toHaveBeenCalled()
    })

    const target = chat.displayMessages.value.find((item) => String(item.id) === 'msg-1')
    expect(target).toBeTruthy()
    const thoughts = (target?.agent_thoughts ?? []) as Array<{ event?: string, id?: string }>
    const progressRows = thoughts.filter((t) => t.event === 'agent_progress')
    expect(
      progressRows.length,
      '接管 run 的路径没有把 agent_progress 写进 agent_thoughts（组件端进度卡会丢）',
    ).toBeGreaterThan(0)
    releaseStream?.()
  })
})
