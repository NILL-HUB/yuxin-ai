import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { QueueEvent } from '@/config'

import TaskProgressTimeline from '../TaskProgressTimeline.vue'

const progressThought = (
  id: string,
  progress: Record<string, unknown>,
  extra: Record<string, unknown> = {},
) => ({
  id,
  position: Number(extra.position ?? 0),
  event: QueueEvent.agentProgress,
  thought: '',
  observation: '',
  tool: '',
  tool_input: { progress: { event_id: id, ...progress } },
  latency: 0,
  created_at: 0,
  ...extra,
})

const mountTimeline = (thoughts: Array<Record<string, unknown>>, loading = false) =>
  mount(TaskProgressTimeline, {
    props: { thoughts, loading },
  })

describe('TaskProgressTimeline.vue', () => {
  it('renders nothing when there is no progress event', () => {
    const wrapper = mountTimeline([
      {
        id: 'other',
        position: 0,
        event: QueueEvent.deepStep,
        tool_input: { timeline: { step_type: 'tool' } },
      },
    ])

    expect(wrapper.find('[data-test="task-progress-timeline"]').exists()).toBe(false)
  })

  it('renders the task breakdown checklist from the plan stage', () => {
    const wrapper = mountTimeline([
      progressThought('plan-1', {
        stage: 'plan',
        status: 'success',
        steps: [
          { text: '查资料', status: 'success' },
          { text: '写报告', status: 'running' },
        ],
      }),
    ])

    expect(wrapper.text()).toContain('任务拆解')
    expect(wrapper.text()).toContain('查资料')
    expect(wrapper.text()).toContain('写报告')
    expect(wrapper.text()).toContain('已完成')
    expect(wrapper.text()).toContain('进行中')
  })

  it('merges running and success of the same event id into one row', () => {
    const wrapper = mountTimeline([
      progressThought('tool-1', {
        stage: 'tool',
        status: 'running',
        tool_label: '统一网页搜索',
      }, { position: 1 }),
      progressThought('tool-1', {
        stage: 'tool',
        status: 'success',
        tool_label: '统一网页搜索',
        duration_ms: 1500,
      }, { position: 2 }),
    ])

    const rows = wrapper.findAll('.task-progress__step')
    expect(rows).toHaveLength(1)
    expect(wrapper.text()).toContain('已使用统一网页搜索')
    expect(wrapper.text()).not.toContain('正在使用统一网页搜索')
  })

  it('shows the failure reason in plain language', () => {
    const wrapper = mountTimeline([
      progressThought('tool-1', {
        stage: 'tool',
        status: 'error',
        tool_label: '电脑操作',
        reason: 'cancelled',
      }),
    ])

    expect(wrapper.text()).toContain('电脑操作未能完成')
    expect(wrapper.text()).toContain('已按你的要求取消')
  })

  it('renders agent cards with per-agent realtime details', () => {
    const wrapper = mountTimeline([
      progressThought('dispatch-1', {
        stage: 'dispatch',
        status: 'success',
        agents: [
          { id: 'task-2', name: '内容撰写', order: 1 },
          { id: 'task-1', name: '资料检索', order: 0 },
        ],
      }, { position: 1 }),
      progressThought('agent-card-1', {
        stage: 'agent',
        status: 'running',
        agent_id: 'task-1',
        agent_name: '资料检索',
      }, { position: 2 }),
      progressThought('agent-detail-1', {
        stage: 'tool',
        status: 'success',
        agent_id: 'task-1',
        tool_label: '统一网页搜索',
      }, { position: 3 }),
      progressThought('agent-card-2', {
        stage: 'agent',
        status: 'success',
        agent_id: 'task-2',
        agent_name: '内容撰写',
        text: '已写完初稿',
      }, { position: 4 }),
    ])

    expect(wrapper.text()).toContain('已派发 2 个智能体')
    const cards = wrapper.findAll('[data-test="task-progress-agent-card"]')
    expect(cards).toHaveLength(2)
    // roster 顺序按 order 排序：资料检索在前
    expect(cards[0].text()).toContain('资料检索')
    expect(cards[1].text()).toContain('内容撰写')
    // 卡片内是该智能体的实时明细与完成摘要
    expect(cards[0].text()).toContain('已使用统一网页搜索')
    expect(cards[1].text()).toContain('已写完初稿')
  })

  it('narrates memory recall and subtask steps in plain language', () => {
    const wrapper = mountTimeline([
      progressThought('memory-1', { stage: 'memory', status: 'running' }, { position: 1 }),
      progressThought('subagent-1', { stage: 'subagent', status: 'success' }, { position: 2 }),
    ])

    expect(wrapper.text()).toContain('正在回忆相关信息')
    expect(wrapper.text()).toContain('子任务已完成')
  })
})
