import { describe, expect, it } from 'vitest'
import { QueueEvent } from '@/shared/config'
import {
  applyChatStreamEvent,
  parseTaskProgressPayload,
  mergeChatHistoryMessages,
  withChatRenderId,
  type StreamEventResponse,
  type StreamMessage,
  type StreamState,
} from '@/shared/views/chat-stream'

const createMessage = (): StreamMessage => ({
  id: '',
  conversation_id: '',
  answer: '',
  answer_parts: [],
  artifacts: [],
  latency: 0,
  total_token_count: 0,
  agent_thoughts: [],
})

const createState = (): StreamState => ({
  position: 0,
  message_id: '',
  task_id: '',
  conversation_id: '',
  billingEvents: [],
})

describe('chat-stream', () => {
  it('appends agent message content and initializes ids', () => {
    const message = createMessage()
    const state = createState()
    const event: StreamEventResponse = {
      event: QueueEvent.agentMessage,
      data: {
        id: 'event-1',
        event: QueueEvent.agentMessage,
        thought: '你好',
        message_id: 'message-1',
        task_id: 'task-1',
        conversation_id: 'conversation-1',
        latency: 1.2,
        total_token_count: 21,
      },
    }

    const result = applyChatStreamEvent(message, event, state)

    expect(result.didUpdate).toBe(true)
    expect(result.state.position).toBe(1)
    expect(result.state.message_id).toBe('message-1')
    expect(result.state.task_id).toBe('task-1')
    expect(result.state.conversation_id).toBe('conversation-1')
    expect(message.id).toBe('message-1')
    expect(message.conversation_id).toBe('conversation-1')
    expect(message.answer).toBe('你好')
    expect(message.latency).toBe(1.2)
    expect(message.total_token_count).toBe(21)
    expect(message.agent_thoughts).toHaveLength(1)
  })

  it('adopts the stop handle from the agent_start frame without any thought or card', () => {
    const message = createMessage()

    const result = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentStart,
        data: {
          event: QueueEvent.agentStart,
          message_id: 'message-start',
          task_id: 'message-start',
          conversation_id: 'conversation-start',
        },
      },
      createState(),
    )

    // 静默消费：不触发 UI 重渲染，但停止句柄（task_id）必须已注入
    expect(result.didUpdate).toBe(false)
    expect(result.state.message_id).toBe('message-start')
    expect(result.state.task_id).toBe('message-start')
    expect(result.state.conversation_id).toBe('conversation-start')
    expect(message.id).toBe('message-start')
    expect(message.agent_thoughts).toHaveLength(0)
    expect(message.answer).toBe('')
  })

  it('adopts conversation_id from a ping frame before message_id exists', () => {
    // 新会话的规划阶段（指挥官选路/装配上下文）可持续几十秒：服务端在会话创建
    // 后补发合成 ping 带上 conversation_id，前端据此立刻显示任务胶囊与工作中状态，
    // 不必等 agent_start。
    const message = createMessage()

    const result = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.ping,
        data: {
          run_id: 'run-1',
          conversation_id: 'conversation-early',
          synthetic: true,
        },
      },
      createState(),
    )

    expect(result.state.conversation_id).toBe('conversation-early')
    expect(message.conversation_id).toBe('conversation-early')
    expect(result.state.message_id).toBe('')
    expect(result.didUpdate).toBe(false)
  })

  it('falls back to message_id when the frame does not carry task_id', () => {
    const result = applyChatStreamEvent(
      createMessage(),
      {
        event: QueueEvent.agentMessage,
        data: {
          message_id: 'message-only',
          conversation_id: 'conversation-only',
        },
      },
      createState(),
    )

    expect(result.state.task_id).toBe('message-only')
    expect(result.state.message_id).toBe('message-only')
  })

  it('prefers aggregate metrics for message-level latency and token count', () => {
    const message = createMessage()

    applyChatStreamEvent(
      message,
      {
        event: QueueEvent.deepComplete,
        data: {
          id: 'deep-complete-1',
          event: QueueEvent.deepComplete,
          thought: '整理执行结果',
          latency: 20,
          total_token_count: 120,
          aggregate_latency: 25,
          aggregate_total_token_count: 150,
        },
      },
      createState(),
    )

    expect(message.agent_thoughts).toHaveLength(1)
    expect(message.agent_thoughts[0].latency).toBe(20)
    expect(message.latency).toBe(25)
    expect(message.total_token_count).toBe(150)
  })

  it('concatenates thought chunks for same event id', () => {
    const message = createMessage()
    let state = createState()

    const firstChunk: StreamEventResponse = {
      event: QueueEvent.agentMessage,
      data: {
        id: 'event-1',
        event: QueueEvent.agentMessage,
        thought: 'Hello',
      },
    }
    const secondChunk: StreamEventResponse = {
      event: QueueEvent.agentMessage,
      data: {
        id: 'event-1',
        event: QueueEvent.agentMessage,
        thought: ' World',
      },
    }

    state = applyChatStreamEvent(message, firstChunk, state).state
    const secondResult = applyChatStreamEvent(message, secondChunk, state)

    expect(secondResult.state.position).toBe(1)
    expect(message.answer).toBe('Hello World')
    expect(message.agent_thoughts).toHaveLength(1)
    expect(message.agent_thoughts[0].thought).toBe('Hello World')
  })

  it('keeps deep thinking chunks separate from agent message chunks', () => {
    const message = createMessage()
    let state = createState()

    const deepThinkingChunk: StreamEventResponse = {
      event: QueueEvent.deepThinking,
      data: {
        id: 'deep-1',
        event: QueueEvent.deepThinking,
        thought: '先拆解任务',
      },
    }
    const deepThinkingChunk2: StreamEventResponse = {
      event: QueueEvent.deepThinking,
      data: {
        id: 'deep-1',
        event: QueueEvent.deepThinking,
        thought: '，再执行',
      },
    }

    state = applyChatStreamEvent(message, deepThinkingChunk, state).state
    const secondResult = applyChatStreamEvent(message, deepThinkingChunk2, state)

    expect(secondResult.state.position).toBe(1)
    expect(message.answer).toBe('')
    expect(message.agent_thoughts).toHaveLength(1)
    expect(message.agent_thoughts[0].event).toBe(QueueEvent.deepThinking)
    expect(message.agent_thoughts[0].thought).toBe('先拆解任务，再执行')
  })

  it('upserts deep step events by id instead of appending duplicate rows', () => {
    const message = createMessage()
    let state = createState()

    const firstStep: StreamEventResponse = {
      event: QueueEvent.deepStep,
      data: {
        id: 'step-1',
        event: QueueEvent.deepStep,
        thought: '正在执行代码',
        tool: 'execute',
        tool_input: {
          timeline: {
            step_type: 'tool',
            status: 'start',
            title: '执行代码',
            detail: 'python3 run.py',
          },
        },
      },
    }
    const secondStep: StreamEventResponse = {
      event: QueueEvent.deepStep,
      data: {
        id: 'step-1',
        event: QueueEvent.deepStep,
        thought: '执行完成',
        observation: 'exit_code=0',
        tool: 'execute',
        tool_input: {
          timeline: {
            step_type: 'tool',
            status: 'success',
            title: '执行代码',
            detail: '执行完成',
          },
        },
        latency: 2.4,
      },
    }

    state = applyChatStreamEvent(message, firstStep, state).state
    const result = applyChatStreamEvent(message, secondStep, state)

    expect(result.state.position).toBe(1)
    expect(message.agent_thoughts).toHaveLength(1)
    expect(message.agent_thoughts[0].thought).toBe('执行完成')
    expect(message.agent_thoughts[0].observation).toBe('exit_code=0')
    expect(message.agent_thoughts[0].latency).toBe(2.4)
  })

  it('records artifact created events as separate timeline items', () => {
    const message = createMessage()

    const result = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.deepArtifactCreated,
        data: {
          id: 'artifact-1',
          event: QueueEvent.deepArtifactCreated,
          thought: 'trip-plan.docx',
          tool: 'artifact',
          tool_input: {
            artifact: {
              name: 'trip-plan.docx',
              url: 'https://example.com/trip-plan.docx',
            },
          },
        },
      },
      createState(),
    )

    expect(result.didUpdate).toBe(true)
    expect(message.agent_thoughts).toHaveLength(1)
    expect(message.agent_thoughts[0].event).toBe(QueueEvent.deepArtifactCreated)
    expect((message.agent_thoughts[0].tool_input as { artifact: { name: string } }).artifact.name).toBe('trip-plan.docx')
    expect(message.artifacts).toEqual([
      {
        name: 'trip-plan.docx',
        url: 'https://example.com/trip-plan.docx',
      },
    ])
    expect(message.answer_parts).toEqual([
      {
        type: 'artifact',
        name: 'trip-plan.docx',
        url: 'https://example.com/trip-plan.docx',
      },
    ])
  })

  it('records image artifact created events as image answer parts', () => {
    const message = createMessage()

    applyChatStreamEvent(
      message,
      {
        event: QueueEvent.deepArtifactCreated,
        data: {
          id: 'artifact-image-1',
          event: QueueEvent.deepArtifactCreated,
          thought: 'cover.png',
          tool: 'artifact',
          tool_input: {
            artifact: {
              name: 'cover.png',
              url: 'https://example.com/cover.png',
              extension: 'png',
              mime_type: 'image/png',
            },
          },
        },
      },
      createState(),
    )

    expect(message.artifacts).toEqual([
      {
        name: 'cover.png',
        url: 'https://example.com/cover.png',
        extension: 'png',
        mime_type: 'image/png',
      },
    ])
    expect(message.answer_parts).toEqual([
      {
        type: 'image',
        url: 'https://example.com/cover.png',
        name: 'cover.png',
        mime_type: 'image/png',
        extension: 'png',
      },
    ])
  })

  it('promotes inline image urls from agent action observations into gallery artifacts', () => {
    const message = createMessage()

    applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentAction,
        data: {
          id: 'tool-action-1',
          event: QueueEvent.agentAction,
          thought: '正在生成图片',
          observation: '✓ 成功生成图像\n图片 1:\n  URL: https://example.com/generated.png\n  提示: 图片已持久化保存，可直接访问和引用',
          tool: 'qwen_image_text_to_image',
          tool_input: {
            prompt: '上海历史建筑',
          },
        },
      },
      createState(),
    )

    expect(message.artifacts).toEqual([
      {
        name: '生成图片',
        url: 'https://example.com/generated.png',
      },
    ])
    expect(message.answer_parts).toEqual([
      {
        type: 'image',
        url: 'https://example.com/generated.png',
        name: '生成图片',
      },
    ])
  })

  it('does not treat page images from code execution as generated artifacts', () => {
    const message = createMessage()

    applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentAction,
        data: {
          id: 'tool-action-page',
          event: QueueEvent.agentAction,
          observation:
            '{"ok":true,"output":"<meta property=\\"og:image\\" content=\\"https://commandcode.ai/cover.jpg\\">"}',
          tool: 'execute_code',
        },
      },
      createState(),
    )

    expect(message.artifacts).toEqual([])
    expect(message.answer_parts).toEqual([])
  })

  it('labels computer screenshots as screenshots instead of generated images', () => {
    const message = createMessage()

    applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentAction,
        data: {
          id: 'tool-action-screen',
          event: QueueEvent.agentAction,
          observation: '![screenshot](https://example.com/screen.png)',
          tool: 'computer_action',
        },
      },
      createState(),
    )

    expect(message.artifacts).toEqual([
      {
        name: '屏幕截图',
        url: 'https://example.com/screen.png',
      },
    ])
  })

  it('extracts image parts from streamed answer text when only a URL is returned', () => {
    const message = createMessage()

    applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentMessage,
        data: {
          id: 'event-image',
          event: QueueEvent.agentMessage,
          thought: '图片 1:\n  URL: https://example.com/generated',
        },
      },
      createState(),
    )

    expect(message.answer_parts).toEqual([
      {
        type: 'text',
        text: '图片 1:\n  URL: https://example.com/generated',
      },
      {
        type: 'image',
        url: 'https://example.com/generated',
      },
    ])
  })

  it('overwrites answer on error event', () => {
    const message = createMessage()
    message.answer = 'previous'

    const result = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.error,
        data: { observation: '执行失败' },
      },
      createState(),
    )

    expect(result.didUpdate).toBe(true)
    expect(message.answer).toBe('执行失败')
  })

  it('does not duplicate answer when backend echoes the same text after error', () => {
    // 余额拦截：error 帧 + 同文案 agent_message（保证刷新后可读）→ 只应显示一遍。
    const message = createMessage()
    const first = applyChatStreamEvent(
      message,
      { event: QueueEvent.error, data: { observation: '余额不足，请充值' } },
      createState(),
    )
    // 流处理器返回新 state（字符串字段），必须链式传递，与生产流式路径一致
    const result = applyChatStreamEvent(
      message,
      { event: QueueEvent.agentMessage, data: { answer: '余额不足，请充值' } },
      first.state,
    )

    expect(result.didUpdate).toBe(true)
    expect(message.answer).toBe('余额不足，请充值')
  })

  it('appends different text after error (non-echo chunk is kept)', () => {
    const message = createMessage()
    const first = applyChatStreamEvent(
      message,
      { event: QueueEvent.error, data: { observation: '上游超时' } },
      createState(),
    )
    applyChatStreamEvent(
      message,
      { event: QueueEvent.agentMessage, data: { answer: '已使用备用模型回答' } },
      first.state,
    )

    expect(message.answer).toBe('上游超时已使用备用模型回答')
  })

  it('sets timeout fallback message on timeout event', () => {
    // 后端未下发文案（旧版本后端 / data 为空）时才用前端兜底常量。
    // 2026-12-05：文案改由后端 `observation` 下发（与 error 分支同口径），
    // 前端常量只在缺失时兜底。
    const message = createMessage()

    applyChatStreamEvent(
      message,
      {
        event: QueueEvent.timeout,
        data: {},
      },
      createState(),
    )

    expect(message.answer).toContain('超时')
    expect(message.answer).toContain('重试')
  })

  it('prefers backend observation text on timeout event', () => {
    // 后端权威：带 observation 时必须原样使用，不被前端常量覆盖。
    // 对应后端 `agent_queue_manager.TIMEOUT_OBSERVATION`（2026-12-05 补）。
    const message = createMessage()
    const backendText = '本次执行等待超时，没能拿到结果。可以重试，或把任务拆小一些再试。'

    applyChatStreamEvent(
      message,
      {
        event: QueueEvent.timeout,
        data: { observation: backendText },
      },
      createState(),
    )

    expect(message.answer).toBe(backendText)
  })

  it('keeps render ids stable while preserving backend ids when available', () => {
    const tempMessage = withChatRenderId(createMessage(), 'debug-chat')
    const historyMessage = withChatRenderId(
      {
        ...createMessage(),
        id: 'message-1',
      },
      'debug-chat',
    )

    expect(tempMessage.render_id).toMatch(/^debug-chat-/)
    expect(historyMessage.render_id).toBe('message-1')
    expect(tempMessage.render_id).not.toBe(historyMessage.render_id)
  })

  it('merges overlapping history pages by message id without duplicating rows', () => {
    const firstPage = [
      withChatRenderId(
        {
          ...createMessage(),
          id: 'message-2',
        },
        'debug-chat',
      ),
      withChatRenderId(
        {
          ...createMessage(),
          id: 'message-1',
        },
        'debug-chat',
      ),
    ]
    const overlappingPage = [
      {
        ...createMessage(),
        id: 'message-1',
        render_id: 'stale-render-id',
      } as StreamMessage & { render_id: string },
      {
        ...createMessage(),
        id: 'message-0',
        render_id: 'older-render-id',
      } as StreamMessage & { render_id: string },
    ]

    const merged = mergeChatHistoryMessages([...firstPage, ...overlappingPage], 'debug-chat')

    expect(merged.map((item) => item.id)).toEqual(['message-2', 'message-1', 'message-0'])
    expect(merged.map((item) => item.render_id)).toEqual([
      'message-2',
      'message-1',
      'older-render-id',
    ])
  })

  it('billing_summary 事件应加入 billingEvents 数组', () => {
    const message = createMessage()
    const state = createState()

    const result = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.billingSummary,
        data: {
          event: QueueEvent.billingSummary,
          source_type: 'summary',
          source_name: 'billing',
          delta_credits: 5,
          total_credits: 12,
          reason: 'mid_summary',
        } as NonNullable<StreamEventResponse['data']>,
      },
      state,
    )

    expect(result.didUpdate).toBe(true)
    expect(result.state.billingEvents).toHaveLength(1)
    expect(result.state.billingEvents[0].event).toBe(QueueEvent.billingSummary)
    expect(result.state.billingEvents[0].total_credits).toBe(12)
    expect(message.agent_thoughts).toHaveLength(0)
  })

  it('orchestrator_routing 事件不应产生空 thought', () => {
    const message = createMessage()
    const state = createState()

    const result = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.orchestratorRouting,
        data: {
          intent: 'chat',
          execution_mode: 'direct_answer',
          complexity: 'low',
          recommended_model_tier: 'cheap',
          risk_level: 'safe',
          reason: 'simple query',
        } as NonNullable<StreamEventResponse['data']>,
      },
      state,
    )

    expect(result.didUpdate).toBe(true)
    expect(result.state.routingDecision).toEqual({
      intent: 'chat',
      execution_mode: 'direct_answer',
      complexity: 'low',
      recommended_model_tier: 'cheap',
      risk_level: 'safe',
      reason: 'simple query',
    })
    expect(message.agent_thoughts).toHaveLength(0)
    expect(message.answer).toBe('')
  })

  it('orchestrator_reject 事件应设置拒绝状态', () => {
    const message = createMessage()
    const state = createState()

    const result = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.orchestratorReject,
        data: {
          reason: 'insufficient_balance',
          message: '余额不足，无法执行该请求',
        },
      },
      state,
    )

    expect(result.didUpdate).toBe(true)
    expect(result.state.orchestratorReject).toEqual({
      reason: 'insufficient_balance',
      message: '余额不足，无法执行该请求',
    })
    expect(message.agent_thoughts).toHaveLength(0)
    expect(message.answer).toBe('')
  })

  it('tool_confirmation_required 应使用确认记录 ID 而非事件 ID', () => {
    const message = createMessage()
    const state = createState()

    const result = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.toolConfirmationRequired,
        data: {
          id: 'event-uuid',
          confirmation_id: 'confirm-123',
          tool: 'os_file_task',
          tool_input: { task: '清理 C 盘垃圾' },
          execution_summary: '预览计划',
          confirmation_status: 'pending',
        },
      },
      state,
    )

    expect(result.didUpdate).toBe(true)
    expect(result.state.toolConfirmationPrompt?.id).toBe('confirm-123')
    expect(result.state.toolConfirmationPrompt?.execution_summary).toBe('预览计划')
    expect(result.state.toolConfirmationPrompt?.status).toBe('pending')
    expect(message.agent_thoughts).toHaveLength(1)
    const askProgress = (
      message.agent_thoughts[0].tool_input as {
        progress: { stage: string; narration: { kind: string; ask_kind: string; count?: number } }
      }
    ).progress
    expect(askProgress.stage).toBe('ask')
    expect(askProgress.narration.kind).toBe('ask')
    expect(askProgress.narration.ask_kind).toBe('tool')
  })

  it('memory_confirmation_required 应归一化机密记忆确认卡片状态', () => {
    const message = createMessage()
    const state = createState()

    const event = {
      event: QueueEvent.memoryConfirmationRequired,
      data: {
        confirmation_id: 'mem-conf-1',
        count: 1,
        memory_items: [
          {
            memory_id: 'm1',
            types: ['phone'],
            label: '手机号',
            preview: '我的手机号是 [PHONE_REDACTED]',
          },
        ],
      },
    } as unknown as StreamEventResponse

    const result = applyChatStreamEvent(message, event, state)

    expect(result.didUpdate).toBe(true)
    expect(result.state.memoryConfirmationPrompt?.confirmation_id).toBe('mem-conf-1')
    expect(result.state.memoryConfirmationPrompt?.status).toBe('pending')
    expect(result.state.memoryConfirmationPrompt?.count).toBe(1)
    expect(result.state.memoryConfirmationPrompt?.items).toEqual([
      {
        memory_id: 'm1',
        types: ['phone'],
        label: '手机号',
        preview: '我的手机号是 [PHONE_REDACTED]',
      },
    ])
    expect(message.agent_thoughts).toHaveLength(1)
    const askProgress = (
      message.agent_thoughts[0].tool_input as {
        progress: { stage: string; narration: { kind: string; ask_kind: string; count?: number } }
      }
    ).progress
    expect(askProgress.narration.kind).toBe('ask')
    expect(askProgress.narration.ask_kind).toBe('memory')
    expect(askProgress.narration.count).toBe(1)
  })

  it('os_file_task agent_action 应把执行结果回填到确认卡片', () => {
    const message = createMessage()
    let state = createState()
    state = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.toolConfirmationRequired,
        data: {
          confirmation_id: 'confirm-123',
          tool: 'os_file_task',
          tool_input: { task: '清理 C 盘垃圾' },
          execution_summary: '预览计划',
          confirmation_status: 'pending',
        },
      },
      state,
    ).state

    const result = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentAction,
        data: {
          id: 'action-1',
          tool: 'os_file_task',
          tool_input: { task: '清理 C 盘垃圾', mode: 'apply' },
          observation: '清理完成，释放 1.2GB',
        },
      },
      state,
    )

    expect(result.state.toolConfirmationPrompt?.execution_summary).toBe('清理完成，释放 1.2GB')
  })

  it('ignores subtask board events (progress 由 agent_progress 承载)', () => {
    const message = createMessage()
    const state = createState()
    const events: StreamEventResponse[] = [
      {
        event: QueueEvent.subtaskStarted,
        data: {
          id: 'msg-1',
          message_id: 'msg-1',
          conversation_id: 'conv-1',
        },
      },
      {
        event: QueueEvent.subtaskRunning,
        data: { id: 'msg-1', task_id: 'subtask_a', status: 'running' },
      },
      {
        event: QueueEvent.subtaskCompleted,
        data: { id: 'subtask_a', task_id: 'subtask_a', status: 'completed' },
      },
    ]

    for (const event of events) {
      const result = applyChatStreamEvent(message, event, state)
      // 看板事件只保留在协议面（/subtasks 查询），不再驱动用户面渲染
      expect(result.didUpdate).toBe(false)
    }
    // 关键：不能落到通用分支污染 agent_thoughts
    expect(message.agent_thoughts).toHaveLength(0)
  })

  it('upserts agent_progress by event id without duplicating rows', () => {
    const message = createMessage()
    const state = createState()
    const baseData = {
      id: 'progress-1',
      message_id: 'msg-1',
      conversation_id: 'conv-1',
      tool: 'search_knowledge_base',
      tool_input: {
        progress: {
          stage: 'tool',
          status: 'running',
          event_id: 'progress-1',
          tool_label: '知识库检索',
        },
      },
    }

    const running = applyChatStreamEvent(
      message,
      { event: QueueEvent.agentProgress, data: { ...baseData } },
      state,
    )
    expect(running.didUpdate).toBe(true)
    expect(message.agent_thoughts).toHaveLength(1)

    const success = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentProgress,
        data: {
          ...baseData,
          tool_input: {
            progress: {
              stage: 'tool',
              status: 'success',
              event_id: 'progress-1',
              tool_label: '知识库检索',
              duration_ms: 1200,
            },
          },
        },
      },
      running.state,
    )

    expect(success.didUpdate).toBe(true)
    // 同一 event_id 原地更新：不新增条目
    expect(message.agent_thoughts).toHaveLength(1)
    const progress = parseTaskProgressPayload(message.agent_thoughts[0])
    expect(progress?.status).toBe('success')
    expect(progress?.tool_label).toBe('知识库检索')
  })

  it('keeps dispatch roster and agent card details from agent_progress', () => {
    const message = createMessage()
    const state = createState()
    const dispatch = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentProgress,
        data: {
          id: 'dispatch-1',
          message_id: 'msg-1',
          conversation_id: 'conv-1',
          tool: '',
          tool_input: {
            progress: {
              stage: 'dispatch',
              status: 'success',
              event_id: 'dispatch-1',
              agents: [
                { id: 'task-1', name: '资料检索', order: 0 },
                { id: 'task-2', name: '内容撰写', order: 1 },
              ],
            },
          },
        },
      },
      state,
    )
    const agentRunning = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentProgress,
        data: {
          id: 'agent-card-1',
          message_id: 'msg-1',
          conversation_id: 'conv-1',
          tool: '',
          tool_input: {
            progress: {
              stage: 'agent',
              status: 'running',
              event_id: 'agent-card-1',
              agent_id: 'task-1',
              agent_name: '资料检索',
            },
          },
        },
      },
      dispatch.state,
    )
    applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentProgress,
        data: {
          id: 'agent-detail-1',
          message_id: 'msg-1',
          conversation_id: 'conv-1',
          tool: 'web_search',
          tool_input: {
            progress: {
              stage: 'tool',
              status: 'success',
              event_id: 'agent-detail-1',
              agent_id: 'task-1',
              tool_label: '统一网页搜索',
            },
          },
        },
      },
      agentRunning.state,
    )

    const payloads = message.agent_thoughts
      .map((thought) => parseTaskProgressPayload(thought))
      .filter((payload): payload is NonNullable<typeof payload> => payload !== null)
    expect(payloads.map((payload) => payload.stage)).toEqual(['dispatch', 'agent', 'tool'])
    expect(payloads[0].agents).toHaveLength(2)
    expect(payloads[2].agent_id).toBe('task-1')
    expect(payloads[2].tool_label).toBe('统一网页搜索')
  })

  it('extracts synthesis_meta from agent_message event', () => {
    const message = createMessage()
    const state = createState()
    const result = applyChatStreamEvent(
      message,
      {
        event: QueueEvent.agentMessage,
        data: {
          id: 'msg-1',
          message_id: 'msg-1',
          conversation_id: 'conv-1',
          answer: '综合后的最终答案',
          summary: '汇总了 3 个子任务的结论',
          confidence: 0.85,
          visible_sources: ['source_1', 'source_2'],
          user_warnings: ['部分子任务结果置信度较低'],
        },
      },
      state,
    )

    expect(result.didUpdate).toBe(true)
    expect(result.state.synthesisMeta).toEqual({
      summary: '汇总了 3 个子任务的结论',
      confidence: 0.85,
      visible_sources: ['source_1', 'source_2'],
      user_warnings: ['部分子任务结果置信度较低'],
    })
    expect(message.answer).toBe('综合后的最终答案')
  })
})

describe('attachment_notes 事件（2026-12-05 补）', () => {
  /**
   * 后端 `assistant_agent_service` 在附件被分层摘要 / 部分页识别失败 /
   * 解析整体失败时下发 `event: attachment_notes` + `{notes: string[]}`。
   * 此前前端**零消费** —— 用户看不到任何降级说明，正是
   * `docs/api/conversation-attachments-api.md` 明令禁止的「静默跳过」。
   */
  it('writes notes into state for rendering', () => {
    const message = createMessage()
    const result = applyChatStreamEvent(
      message,
      {
        event: 'attachment_notes',
        data: { notes: ['文档较长，已做分层摘要', '第 3 页图片识别失败'] },
      },
      createState(),
    )

    expect(result.state.attachmentNotes).toEqual([
      '文档较长，已做分层摘要',
      '第 3 页图片识别失败',
    ])
  })

  it('ignores empty or malformed notes', () => {
    const message = createMessage()
    const empty = applyChatStreamEvent(
      message,
      { event: 'attachment_notes', data: { notes: [] } },
      createState(),
    )
    expect(empty.state.attachmentNotes).toBeUndefined()

    const malformed = applyChatStreamEvent(
      message,
      { event: 'attachment_notes', data: { notes: 'not-an-array' } },
      createState(),
    )
    expect(malformed.state.attachmentNotes).toBeUndefined()
  })

  it('appends an agent_thought so all three ends can render it', () => {
    // 只写 state 不够：三端渲染链读的是 message.agent_thoughts。
    // 追加一条 event=attachment_notes 的 thought，复用既有时间线渲染，
    // 且刷新后能从历史消息恢复（后端把该事件随消息落库）。
    const message = createMessage()
    applyChatStreamEvent(
      message,
      { event: 'attachment_notes', data: { notes: ['已做分层摘要'] } },
      createState(),
    )
    const thoughts = (message.agent_thoughts ?? []) as Array<{ event?: string, observation?: string }>
    const note = thoughts.find((t) => t.event === 'attachment_notes')
    expect(note).toBeTruthy()
    expect(note?.observation).toContain('已做分层摘要')
  })

  it('filters blank entries', () => {
    const message = createMessage()
    const result = applyChatStreamEvent(
      message,
      { event: 'attachment_notes', data: { notes: ['  有效说明  ', '', null, '  '] } },
      createState(),
    )
    expect(result.state.attachmentNotes).toEqual(['有效说明'])
  })
})

describe('schedule_suggestion 事件（2026-12-05 补）', () => {
  /**
   * 后端在重复任务检测命中时无条件下发该事件。此前 `chat-stream` 没有分支，
   * 落入兜底 `thoughts.push(...)` 但所有渲染白名单都不含它 → 非 PC 端
   * 完全看不到「要不要建定时任务」的建议。
   */
  it('writes suggestion into state and does not pollute thoughts', () => {
    const message = createMessage()
    const result = applyChatStreamEvent(
      message,
      {
        event: 'schedule_suggestion',
        data: { title: '每日行业简报', schedule: '0 9 * * *' },
      },
      createState(),
    )

    expect(result.state.scheduleSuggestion).toMatchObject({ title: '每日行业简报' })
    const thoughts = (message.agent_thoughts ?? []) as Array<{ event?: string }>
    expect(thoughts.some((t) => t.event === 'schedule_suggestion')).toBe(false)
  })
})
