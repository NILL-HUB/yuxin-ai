import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { QueueEvent } from '@/shared/config'

vi.mock('@/shared/services/assistant-agent', () => ({ getBackgroundTaskStatus: vi.fn() }))

import ChatProgressCards from '../chat/ChatProgressCards.vue'
import ChatCollapsibleCard from '../chat/ChatCollapsibleCard.vue'

const progressThought = (
  id: string,
  progress: Record<string, unknown>,
  position = 0,
) => ({
  id,
  position,
  event: QueueEvent.agentProgress,
  tool_input: { progress: { event_id: id, ...progress } },
})

const mountCards = (thoughts: Array<Record<string, unknown>>, technical = false) =>
  mount(ChatProgressCards, { props: { thoughts, technical } })

describe('ChatProgressCards.vue', () => {
  it('renders nothing without progress events', () => {
    const wrapper = mountCards([
      { id: 'x', position: 0, event: QueueEvent.agentThought, tool_input: {} },
    ])

    expect(wrapper.find('[data-test="chat-progress-cards"]').exists()).toBe(false)
  })

  it('renders the todo card for the plan stage (collapsed by default)', () => {
    const wrapper = mountCards([
      progressThought('plan-1', {
        stage: 'plan',
        status: 'success',
        steps: [
          { text: '查资料', status: 'success' },
          { text: '写报告', status: 'running' },
        ],
      }),
    ])

    const todo = wrapper.get('[data-test="chat-todo-card"]')
    expect(todo.text()).toContain('任务拆解')
    expect(todo.text()).toContain('已完成 1/2')
    // 默认折叠：步骤正文不可见
    expect(todo.text()).not.toContain('写报告')
  })

  it('renders a tool call card with plain-language status', () => {
    const wrapper = mountCards([
      progressThought('tool-1', {
        stage: 'tool',
        status: 'success',
        tool_label: '知识库检索',
        duration_ms: 1200,
      }),
    ])

    const tool = wrapper.get('[data-test="chat-tool-call-card"]')
    expect(tool.text()).toContain('知识库检索')
    expect(tool.text()).toContain('1秒')
  })

  it('shows the failure reason in plain language', () => {
    const wrapper = mountCards([
      progressThought('tool-1', {
        stage: 'tool',
        status: 'error',
        tool_label: '电脑操作',
        reason: 'cancelled',
      }),
    ])

    // 失败在总览层先给一句人话（具体原因由后端 summary 决定是否展开）
    expect(wrapper.text()).toContain('有 1 步没成')
    expect(wrapper.text()).toContain('电脑操作')
  })

  it('renders agent cards with per-agent details and keeps running cards open', () => {
    const wrapper = mountCards([
      progressThought('dispatch', {
        stage: 'dispatch',
        status: 'success',
        agents: [{ id: 'task-1', name: '资料检索', order: 0 }],
      }, 1),
      progressThought('agent-1', {
        stage: 'agent',
        status: 'running',
        agent_id: 'task-1',
        agent_name: '资料检索',
      }, 2),
      progressThought('agent-tool', {
        stage: 'tool',
        status: 'success',
        agent_id: 'task-1',
        tool_label: '统一网页搜索',
      }, 3),
    ])

    const card = wrapper.get('[data-test="chat-agent-card"]')
    expect(card.text()).toContain('资料检索')
    // 摘要升级为「状态 + 步骤数」，比单独一个状态词更能说明干到哪了
    expect(card.text()).toContain('运行中')
    expect(card.text()).toContain('1 个步骤')
    // 运行中的卡片默认展开，实时明细可见
    expect(card.text()).toContain('统一网页搜索')
  })

  it('narrates memory recall in plain language', () => {
    const wrapper = mountCards([
      progressThought('mem-1', {
        stage: 'memory',
        status: 'running',
        // 叙述类型由后端结构化下发（narration.kind），为空时不渲染模板句
        narration: { kind: 'memory', memory_items: ['偏好简洁的新闻'] },
      }),
    ])

    expect(wrapper.text()).toContain('翻了翻之前的记录')
  })
})

describe('ChatCollapsibleCard.vue', () => {
  it('toggles the body on head click', async () => {
    const wrapper = mount(ChatCollapsibleCard, {
      props: { title: '工具步骤' },
      slots: { default: '<p class="body-content">细节</p>' },
    })

    expect(wrapper.find('.body-content').exists()).toBe(false)
    await wrapper.get('.chat-card__head').trigger('click')
    expect(wrapper.find('.body-content').exists()).toBe(true)
  })

  it('renders as a static row when not collapsible', () => {
    const wrapper = mount(ChatCollapsibleCard, {
      props: { title: '记忆', collapsible: false },
    })

    expect(wrapper.find('.chat-card__chevron').exists()).toBe(false)
  })

  it('syncs open state when defaultOpen changes (running card auto-expands)', async () => {
    const wrapper = mount(ChatCollapsibleCard, {
      props: { title: '子智能体', defaultOpen: false },
      slots: { default: '<p class="body-content">明细</p>' },
    })

    expect(wrapper.find('.body-content').exists()).toBe(false)
    await wrapper.setProps({ defaultOpen: true })
    expect(wrapper.find('.body-content').exists()).toBe(true)
  })

  it('polls a running background task and updates the card after SSE ends', async () => {
    const { getBackgroundTaskStatus } = await import('@/shared/services/assistant-agent')
    const mocked = vi.mocked(getBackgroundTaskStatus)
    mocked.mockResolvedValue({
      data: {
        ok: true,
        status: 'success',
        progress: {
          stage: 'tool',
          status: 'success',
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
      const wrapper = mount(ChatProgressCards, {
        props: {
          thoughts: [
            progressThought(
              'bg-1',
              {
                stage: 'tool',
                status: 'running',
                tool_kind: 'terminal',
                background: true,
                task_id: 'bg-1',
                command: 'sleep 1',
                summary: '后台任务已启动',
              },
              1,
            ),
          ],
        },
        global: {
          stubs: { 'a-button': { template: '<button><slot /></button>' } },
        },
      })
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
