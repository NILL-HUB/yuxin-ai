import { flushPromises, shallowMount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

vi.mock('@/shared/services/schedule-task', () => ({
  createScheduleTask: vi.fn().mockResolvedValue({ data: {} }),
  updateScheduleTask: vi.fn().mockResolvedValue({ data: {} }),
  humanizeScheduleCron: vi.fn().mockResolvedValue({ data: { cron_humanized: '每天 14:00' } }),
  parseScheduleIntent: vi.fn().mockResolvedValue({ data: {} }),
  rejectScheduleSuggestion: vi.fn(),
}))

vi.mock('@/shared/services/admin-agents', () => ({
  listAgents: vi.fn().mockResolvedValue([]),
}))

vi.mock('@/shared/services/app', () => ({
  getAppsWithPage: vi.fn().mockResolvedValue({ data: { list: [] } }),
}))

vi.mock('@/user/services/my-apps', () => ({
  listMyApps: vi.fn().mockResolvedValue({
    data: { list: [{ id: 'app-1', name: '我的助手', icon: '' }] },
  }),
}))

vi.mock('@/shared/components/ExecutionLocationChip.vue', () => ({
  default: { name: 'ExecutionLocationChip', template: '<div />' },
}))

const routeState = vi.hoisted(() => ({ path: '/', meta: {} as Record<string, unknown> }))

vi.mock('vue-router', () => ({
  useRoute: () => routeState,
}))

vi.mock('@arco-design/web-vue', () => ({
  Message: {
    error: vi.fn(),
    success: vi.fn(),
    warning: vi.fn(),
  },
}))

import { nextTick } from 'vue'

import CreateScheduleWizard from '../CreateScheduleWizard.vue'
import { updateScheduleTask } from '@/shared/services/schedule-task'
import { listAgents } from '@/shared/services/admin-agents'
import { listMyApps } from '@/user/services/my-apps'

const intervalTask = {
  id: 'task-interval-1',
  name: '间隔测试',
  prompt: '测试',
  app_id: null,
  admin_agent_id: null,
  task_type: 'assistant_chat' as const,
  input_params: {},
  trigger_type: 'interval' as const,
  cron_expression: '0 0 0 * * *',
  cron_humanized: '',
  interval_config: { unit: 'day' as const, every: 2, hours: 14 },
  run_at: null,
  enabled: true,
  status: 'active',
  description: '',
  run_count: 0,
  last_run_at: null,
  last_run_status: null,
  last_result: null,
  next_run_at: null,
  created_at: 0,
  updated_at: 0,
}

const cronTask = {
  ...intervalTask,
  id: 'task-cron-1',
  trigger_type: 'cron' as const,
  cron_expression: '0 30 14 * * *',
  cron_humanized: '每天 14:30',
  interval_config: {},
}

// 每周一和周五 17:00（多选周几）
const multiWeekdayTask = {
  ...intervalTask,
  id: 'task-multi-1',
  trigger_type: 'cron' as const,
  cron_expression: '0 0 17 * * 1,5',
  cron_humanized: '每周一、周五 17:00:00',
  interval_config: {},
}

// 单次任务：指定时刻执行一次后自动归档
const onceTask = {
  ...intervalTask,
  id: 'task-once-1',
  name: '单次整理文档',
  trigger_type: 'once' as const,
  cron_expression: '',
  cron_humanized: '仅执行一次：2026-09-13 15:00',
  interval_config: {},
  run_at: 1789282800,
}

describe('CreateScheduleWizard 日历与间隔同步', () => {
  it('用户上下文从「我的应用」加载可绑定应用', async () => {
    routeState.path = '/schedules'
    const wrapper = shallowMount(CreateScheduleWizard, {
      props: { visible: false, task: cronTask },
    })
    await nextTick()
    await wrapper.setProps({ visible: true })
    await flushPromises()

    expect(listMyApps).toHaveBeenCalled()
  })

  it('日历区渲染全部周期类型（含按分钟/按小时）', async () => {
    const wrapper = shallowMount(CreateScheduleWizard, {
      props: { visible: false, task: cronTask },
    })
    await nextTick()
    await wrapper.setProps({ visible: true })
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('每天')
    expect(text).toContain('每周')
    expect(text).toContain('每月')
    expect(text).toContain('按分钟')
    expect(text).toContain('按小时')
    expect(text).toContain('当前设置')
  })

  it('编辑 interval 任务时，日历摘要显示间隔配置', async () => {
    const wrapper = shallowMount(CreateScheduleWizard, {
      props: { visible: false, task: intervalTask },
    })
    await nextTick()
    await wrapper.setProps({ visible: true })
    await flushPromises()

    expect(wrapper.text()).toContain('每隔 2 天 14:00')
  })

  it('编辑 cron 任务时，日历摘要显示 cron 描述', async () => {
    const wrapper = shallowMount(CreateScheduleWizard, {
      props: { visible: false, task: cronTask },
    })
    await nextTick()
    await wrapper.setProps({ visible: true })
    await flushPromises()

    expect(wrapper.text()).toContain('每天 14:30')
  })

  it('编辑每周一和周五任务时，日历摘要显示多周几描述', async () => {
    const wrapper = shallowMount(CreateScheduleWizard, {
      props: { visible: false, task: multiWeekdayTask },
    })
    await nextTick()
    await wrapper.setProps({ visible: true })
    await flushPromises()

    expect(wrapper.text()).toContain('每周一、周五 17:00:00')
  })
})

describe('CreateScheduleWizard 单次任务', () => {
  it('提供单次任务触发类型选项', async () => {
    const wrapper = shallowMount(CreateScheduleWizard, {
      props: { visible: false, task: cronTask },
    })
    await nextTick()
    await wrapper.setProps({ visible: true })
    await flushPromises()

    expect(wrapper.text()).toContain('单次任务')
  })

  it('编辑单次任务时，日历摘要显示仅执行一次的时刻', async () => {
    const wrapper = shallowMount(CreateScheduleWizard, {
      props: { visible: false, task: onceTask },
    })
    await nextTick()
    await wrapper.setProps({ visible: true })
    await flushPromises()

    expect(wrapper.text()).toContain('单次执行时间')
    expect(wrapper.text()).toContain('仅执行一次：')
    // 单次任务不展示 cron 公式编辑区
    expect(wrapper.text()).not.toContain('快捷预设')
  })
})

describe('CreateScheduleWizard 管理端 Agent 绑定', () => {
  it('admin 上下文展示绑定 Agent 下拉，选中后提交 admin_agent_id 与 chat 类型', async () => {
    routeState.path = '/admin/schedules'
    vi.mocked(listAgents).mockResolvedValue([
      { id: 'agent-1', name: '巡检助手' },
    ] as never)

    const wrapper = shallowMount(CreateScheduleWizard, {
      props: { visible: false, task: cronTask },
    })
    await nextTick()
    await wrapper.setProps({ visible: true })
    await flushPromises()

    expect(wrapper.text()).toContain('绑定管理端 Agent')

    const agentSelect = wrapper
      .findAll('select')
      .find((node) => node.text().includes('巡检助手'))
    expect(agentSelect).toBeTruthy()

    await agentSelect!.setValue('agent-1')

    const saveButton = wrapper
      .findAll('button')
      .find((btn) => btn.text().includes('保存修改'))
    expect(saveButton).toBeTruthy()
    await saveButton!.trigger('click')
    await flushPromises()

    expect(updateScheduleTask).toHaveBeenCalledWith(
      'task-cron-1',
      expect.objectContaining({
        admin_agent_id: 'agent-1',
        app_id: null,
        task_type: 'admin_agent_chat',
      }),
      true,
    )

    routeState.path = '/'
  })
})
