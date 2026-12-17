/**
 * 任务坞浮层定位回归（2026-12-17 用户反馈）：
 * 首次出现任务时自动展开，面板必须等任务胶囊渲染/布局完成后定位到胶囊上方，
 * 不能沿用胶囊渲染前的旧坐标（否则会盖住输入框）；关闭再手动打开才正常的历史缺陷。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'

const listRunningTasks = vi.fn()
vi.mock('@/shared/services/running-tasks', () => ({
  listRunningTasks: (...args: unknown[]) => listRunningTasks(...args),
  operateRunningTask: vi.fn(),
  resumeSubtask: vi.fn(),
}))

vi.mock('@/shared/services/realtime-signal', () => ({
  subscribeRealtimeSignal: () => () => {},
}))

// 轮询器在挂载时立即跑一次（不依赖真实定时器）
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
  Modal: { warning: vi.fn() },
}))

import TaskDock from '../TaskDock.vue'

const activeItem = {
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
  cancellable: false,
  detail: {},
}

let wrapper: VueWrapper | null = null

beforeEach(() => {
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1024 })
  Object.defineProperty(window, 'innerHeight', { configurable: true, value: 768 })
  listRunningTasks.mockReset()
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  document.body.innerHTML = ''
})

describe('TaskDock 首次自动展开定位', () => {
  it('等任务胶囊渲染后再定位到胶囊上方（不沿用渲染前旧坐标遮挡输入框）', async () => {
    let resolveTasks: ((value: unknown) => void) | null = null
    listRunningTasks.mockReturnValue(
      new Promise((resolve) => {
        resolveTasks = resolve
      }),
    )

    wrapper = mount(TaskDock, {
      props: { conversationId: 'conv-1' },
      attachTo: document.body,
      global: {
        stubs: {
          'a-button': { template: '<button><slot /></button>' },
        },
      },
    })
    await nextTick()

    const trigger = wrapper.find('span.inline-flex').element as HTMLElement
    expect(trigger).toBeTruthy()
    // 模拟真实布局：胶囊未渲染时锚点还在下方旧位置（700）；胶囊插入后整体顶到 640。
    // 修复前在同一个 tick 立刻读取的是 700 → panel bottom=76（底边 692，压住输入区）；
    // 修复后等 DOM 更新再读取 640 → panel bottom=136（底边 632，恰在胶囊上方 8px）。
    trigger.getBoundingClientRect = () => {
      const chipsRendered = wrapper?.find('[data-test="task-dock-chips"]').exists() ?? false
      const top = chipsRendered ? 640 : 700
      return {
        x: 100,
        y: top,
        top,
        left: 100,
        bottom: top + 30,
        right: 220,
        width: 120,
        height: 30,
        toJSON: () => ({}),
      } as DOMRect
    }

    resolveTasks?.({ data: { items: [activeItem] } })
    await flushPromises()
    await nextTick()
    await flushPromises()

    expect(wrapper.find('[data-test="task-dock-chips"]').exists()).toBe(true)
    const panel = document.body.querySelector('[data-test="task-dock-panel"]') as HTMLElement
    expect(panel).toBeTruthy()
    expect(panel.style.position).toBe('fixed')
    expect(panel.style.left).toBe('100px')
    expect(panel.style.bottom).toBe('136px')
    // 面板底边 = 768 - 136 = 632 < 胶囊顶边 640，确实位于胶囊上方
    const panelBottomEdge = window.innerHeight - Number.parseFloat(panel.style.bottom)
    expect(panelBottomEdge).toBeLessThanOrEqual(640 - 8)
  })
})
