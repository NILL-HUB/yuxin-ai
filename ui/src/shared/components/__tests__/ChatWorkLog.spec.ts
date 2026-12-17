import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { QueueEvent } from '@/shared/config'

vi.mock('@/shared/services/assistant-agent', () => ({
  getBackgroundTaskStatus: vi.fn(),
  getConversationTasks: vi.fn(),
  getConversationTaskDetail: vi.fn(),
}))

import ChatWorkLog from '../chat/ChatWorkLog.vue'

const progressThought = (
  id: string,
  progress: Record<string, unknown>,
  position = 0,
) => ({
  id,
  position,
  event: QueueEvent.agentProgress,
  tool_input: {
    progress: { event_id: id, row_id: id, row_kind: progress.row_kind, ...progress },
  },
})

const mountLog = (
  thoughts: Array<Record<string, unknown>>,
  props: Record<string, unknown> = {},
) => mount(ChatWorkLog, { props: { thoughts, ...props } })

describe('ChatWorkLog.vue', () => {
  it('renders nothing without progress events', () => {
    const wrapper = mountLog([
      { id: 'x', position: 0, event: QueueEvent.agentThought, tool_input: {} },
    ])

    expect(wrapper.find('[data-test="chat-worklog"]').exists()).toBe(false)
  })

  it('renders a single-line work log instead of a card stack', async () => {
    const wrapper = mountLog([
      progressThought('thought-1', {
        stage: 'thought',
        status: 'success',
        row_kind: 'thought',
        narration: { kind: 'thought', status: 'success', text: '我先查一下资料' },
      }, 1),
      progressThought('tool-1', {
        stage: 'tool',
        status: 'success',
        row_kind: 'tool',
        tool_label: '知识库检索',
        summary: '找到 3 条结果',
        duration_ms: 1200,
      }, 2),
      progressThought('memory-1', {
        stage: 'memory',
        status: 'success',
        row_kind: 'memory',
        narration: { kind: 'memory', status: 'success', memory_items: ['偏好简洁周报', '关注 AI'] },
      }, 3),
    ], { loading: true })

    expect(wrapper.find('[data-test="chat-progress-cards"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="chat-worklog"]').exists()).toBe(true)
    expect(wrapper.findAll('[data-test="worklog-row"]')).toHaveLength(3)
    const text = wrapper.text()
    expect(text).toContain('知识库检索')
    expect(text).toContain('找到 3 条结果')
    expect(text).toContain('2 条')
    expect(text).toContain('我先查一下资料')
    // 旧模板旁白不得再进入用户面
    expect(text).not.toContain('有 1 步没成，我在换办法')
    expect(text).not.toContain('翻了翻之前的记录')
  })

  it('shows the stopped summary and expands rows after click', async () => {
    const wrapper = mountLog([
      progressThought('tool-1', {
        stage: 'tool',
        status: 'running',
        row_kind: 'tool',
        tool_label: '网页研究',
      }, 1),
    ], { stopped: true, loading: false })

    const summary = wrapper.get('[data-test="chat-worklog-summary"]')
    expect(summary.text()).toContain('已停止')
    expect(wrapper.text()).toContain('已停止生成，等待你的新指令')

    await summary.trigger('click')
    const row = wrapper.get('[data-test="worklog-row"]')
    expect(row.attributes('data-status')).toBe('cancelled')
    expect(row.text()).toContain('已取消')
  })

  it('expands a thought row to show the full reasoning text', async () => {
    const wrapper = mountLog([
      progressThought('thought-1', {
        stage: 'thought',
        status: 'success',
        row_kind: 'thought',
        narration: { kind: 'thought', status: 'success', text: '第一句\n第二句详细思考' },
      }, 1),
    ], { loading: true })

    const row = wrapper.get('[data-test="worklog-row"]')
    expect(wrapper.find('[data-test="worklog-thought-text"]').exists()).toBe(false)

    await row.get('.worklog-row__trigger').trigger('click')
    expect(row.text()).toContain('第一句')
    expect(row.text()).toContain('第二句详细思考')
  })

  it('shows terminal output details only when a tool row is expanded', async () => {
    const wrapper = mountLog([
      progressThought('terminal-1', {
        stage: 'tool',
        status: 'success',
        row_kind: 'tool',
        tool_label: '本机终端',
        tool_kind: 'terminal',
        command: 'npm test',
        summary: '命令执行完成',
        output_preview: '2 passed',
        exit_code: 0,
      }, 1),
    ], { loading: true })

    const row = wrapper.get('[data-test="worklog-row"]')
    expect(row.text()).toContain('命令执行完成')
    expect(wrapper.find('[data-test="worklog-terminal-output"]').exists()).toBe(false)

    await row.get('.worklog-row__trigger').trigger('click')
    expect(row.text()).toContain('npm test')
    expect(row.get('[data-test="worklog-terminal-output"]').text()).toContain('2 passed')
  })

  it('renders nested subagent rows', async () => {
    const wrapper = mountLog([
      progressThought('dispatch-1', {
        stage: 'dispatch',
        status: 'success',
        row_kind: 'dispatch',
        agents: [{ id: 'agent-1', name: '资料检索', order: 0 }],
      }, 1),
      progressThought('agent-1', {
        stage: 'agent',
        status: 'running',
        row_kind: 'agent',
        agent_id: 'agent-1',
        agent_name: '资料检索',
      }, 2),
      progressThought('agent-tool-1', {
        stage: 'tool',
        status: 'success',
        row_kind: 'tool',
        agent_id: 'agent-1',
        tool_label: '统一网页搜索',
        summary: '找到 2 条结果',
      }, 3),
    ], { loading: true })

    const subagent = wrapper.get('[data-kind="subagent"]')
    expect(subagent.text()).toContain('资料检索')
    expect(subagent.text()).toContain('统一网页搜索')
  })

  it('polls a running background task and updates the row after SSE ends', async () => {
    const { getBackgroundTaskStatus } = await import('@/shared/services/assistant-agent')
    const mocked = vi.mocked(getBackgroundTaskStatus)
    mocked.mockResolvedValue({
      data: {
        ok: true,
        status: 'success',
        progress: {
          stage: 'tool',
          status: 'success',
          row_kind: 'tool',
          tool_label: '本机终端',
          tool_kind: 'terminal',
          background: true,
          task_id: 'bg-1',
          command: 'sleep 1',
          summary: '后台任务已完成',
          output_preview: 'done',
          exit_code: 0,
        },
      },
    } as never)
    vi.useFakeTimers()
    try {
      const wrapper = mountLog([
        progressThought('bg-1', {
          stage: 'tool',
          status: 'running',
          row_kind: 'tool',
          tool_label: '本机终端',
          tool_kind: 'terminal',
          background: true,
          task_id: 'bg-1',
          command: 'sleep 1',
          summary: '后台任务已启动',
        }, 1),
      ])
      await vi.advanceTimersByTimeAsync(2200)
      await flushPromises()
      expect(mocked).toHaveBeenCalledWith('bg-1')
      expect(wrapper.text()).toContain('后台任务已完成')
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
      mocked.mockReset()
    }
  })
})
