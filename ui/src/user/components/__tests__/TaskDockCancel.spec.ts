/**
 * 任务坞「终止」入口（回归保护）：
 * 子代理可终止时必须渲染终止按钮，点击先二次确认再调 cancel 接口。
 *
 * 背景：后端早已返回 cancellable 并支持按 kind 终止，但任务坞长期没有按钮，
 * 用户无法单独停子代理（2026-11-25 补齐）。这里锁住「有入口 + 有防呆」。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'

const listRunningTasks = vi.fn()
const operateRunningTask = vi.fn()
const modalWarning = vi.fn()

vi.mock('@/shared/services/running-tasks', () => ({
  listRunningTasks: (...args: unknown[]) => listRunningTasks(...args),
  operateRunningTask: (...args: unknown[]) => operateRunningTask(...args),
}))

vi.mock('@/shared/services/realtime-signal', () => ({
  subscribeRealtimeSignal: () => () => {},
}))

// 轮询器在挂载时只 start（首次执行可能延迟到 activeMs）：测试里改为立即跑一次
vi.mock('@/shared/hooks/use-adaptive-polling', () => ({
  createAdaptivePolling: (options: { run: () => unknown }) => ({
    start: () => {
      void options.run()
    },
    stop: () => {},
    wake: () => {},
    setActiveMs: () => {},
  }),
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: { success: vi.fn(), error: vi.fn() },
  Modal: { warning: (...args: unknown[]) => modalWarning(...args) },
}))

import TaskDock from '../TaskDock.vue'

const agentItem = {
  id: 'sub-1',
  kind: 'subtask',
  title: '调研子代理',
  status: 'running',
  started_at: 1_700_000_000,
  conversation_id: 'conv-1',
  message_id: 'msg-1',
  parent_id: '',
  suspendable: false,
  resumable: false,
  cancellable: true,
  detail: { source: 'agent_control', subagent_id: 'sub-1' },
}

beforeEach(() => {
  listRunningTasks.mockResolvedValue({ data: { items: [agentItem] } })
  operateRunningTask.mockResolvedValue({ data: { ok: true } })
  modalWarning.mockReset()
})

describe('TaskDock 子代理终止', () => {
  it('可终止的子代理渲染「终止」，点击先二次确认再调 cancel', async () => {
    const wrapper = mount(TaskDock, {
      props: { conversationId: 'conv-1' },
      global: {
        stubs: {
          teleport: true,
          // AppButton 根节点是 arco 的 a-button；测试环境未注册 arco 插件，
          // 换成原生 button（属性/事件自动落在根元素上），否则按钮不可查询。
          'a-button': { template: '<button><slot /></button>' },
        },
      },
    })
    await flushPromises()
    await nextTick()
    await flushPromises()
    expect(listRunningTasks).toHaveBeenCalledWith('conv-1')
    expect(wrapper.text()).toContain('调研子代理')
    const cancelButton = wrapper.findAll('button').find((btn) => btn.text() === '终止')
    expect(cancelButton).toBeTruthy()

    await cancelButton!.trigger('click')
    expect(modalWarning).toHaveBeenCalledTimes(1)
    // 未确认前不得调用终止接口（防误触）
    expect(operateRunningTask).not.toHaveBeenCalled()

    const options = modalWarning.mock.calls[0][0] as { onOk: () => Promise<void> }
    await options.onOk()
    expect(operateRunningTask).toHaveBeenCalledWith('conv-1', 'subtask', 'sub-1', 'cancel')
    wrapper.unmount()
  })

  it('不可终止的任务不渲染「终止」', async () => {
    listRunningTasks.mockResolvedValue({
      data: { items: [{ ...agentItem, cancellable: false }] },
    })
    const wrapper = mount(TaskDock, {
      props: { conversationId: 'conv-1' },
      global: {
        stubs: {
          teleport: true,
          // AppButton 根节点是 arco 的 a-button；测试环境未注册 arco 插件，
          // 换成原生 button（属性/事件自动落在根元素上），否则按钮不可查询。
          'a-button': { template: '<button><slot /></button>' },
        },
      },
    })
    await flushPromises()
    expect(wrapper.findAll('button').some((btn) => btn.text() === '终止')).toBe(false)
    wrapper.unmount()
  })
})
