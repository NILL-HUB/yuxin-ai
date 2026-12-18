import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import zhCN from '@/shared/i18n/messages/zh-CN/space'
import userRecycleBin from '@/shared/i18n/messages/zh-CN/userRecycleBin'

const mocks = vi.hoisted(() => ({
  listScheduleTasks: vi.fn(),
  listScheduleTaskRuns: vi.fn(),
  enableScheduleTask: vi.fn(),
  runScheduleTaskNow: vi.fn(),
  deleteScheduleTask: vi.fn(),
}))

const routeState = vi.hoisted(() => ({
  path: '/admin/schedules',
  meta: { realm: 'admin' } as Record<string, unknown>,
  query: {} as Record<string, unknown>,
}))

vi.mock('@/shared/services/schedule-task', () => ({
  listScheduleTasks: mocks.listScheduleTasks,
  listScheduleTaskRuns: mocks.listScheduleTaskRuns,
  enableScheduleTask: mocks.enableScheduleTask,
  runScheduleTaskNow: mocks.runScheduleTaskNow,
  deleteScheduleTask: mocks.deleteScheduleTask,
  updateScheduleTask: vi.fn(),
  createScheduleTask: vi.fn(),
  humanizeScheduleCron: vi.fn(),
  parseScheduleIntent: vi.fn(),
  rejectScheduleSuggestion: vi.fn(),
}))

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return {
    ...actual,
    useRoute: () => routeState,
    useRouter: () => ({ push: vi.fn(), back: vi.fn() }),
  }
})

vi.mock('@arco-design/web-vue', () => ({
  Message: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() },
}))

import SchedulesListView from '../ListView.vue'

const baseTask = {
  id: 'task-user-1',
  name: '每天提醒我喝水',
  prompt: '提醒喝水',
  app_id: null,
  admin_agent_id: null,
  task_type: 'assistant_chat' as const,
  input_params: {},
  trigger_type: 'cron' as const,
  cron_expression: '0 0 9 * * *',
  cron_humanized: '每天 9 点',
  interval_config: {},
  run_at: null,
  enabled: true,
  status: 'active',
  description: '',
  desktop_device_id: null,
  owner_type: 'user' as const,
  account_id: 'acc-1',
  owner_name: '林小满',
  run_count: 3,
  last_run_at: null,
  last_run_status: 'success',
  last_result: null,
  next_run_at: null,
  created_at: 1710000000,
  updated_at: 1710000000,
}

const adminTask = {
  ...baseTask,
  id: 'task-admin-1',
  name: '平台巡检任务',
  owner_type: 'admin' as const,
  account_id: 'platform-acc',
  owner_name: '',
}

const slotStub = { template: '<div><slot /></div>' }

const inputSearchStub = {
  props: ['modelValue', 'placeholder'],
  emits: ['update:modelValue', 'search', 'clear'],
  template: '<input class="user-search" :value="modelValue" :placeholder="placeholder" @input="$emit(\'update:modelValue\', $event.target.value)" @keyup.enter="$emit(\'search\', $event.target.value)" />',
}

function mountAdminList() {
  const i18n = createI18n({
    legacy: false,
    locale: 'zh-CN',
    messages: { 'zh-CN': { space: zhCN, userRecycleBin } },
  })
  return mount(SchedulesListView, {
    global: {
      plugins: [i18n],
      stubs: {
        AppPageScroll: slotStub,
        AppTableScroll: slotStub,
        AppPagination: true,
        PlainTextBlock: true,
        CreateScheduleWizard: true,
        'a-input-search': inputSearchStub,
        UserRecycleBinDeleteModal: true,
        'user-recycle-bin-delete-modal': true,
        'icon-plus': true,
        'icon-history': true,
        'icon-schedule': true,
        'icon-edit': true,
        'icon-loading': true,
        'icon-play-arrow': true,
        'icon-delete': true,
        'icon-list': true,
      },
    },
  })
}

function findAdminTab(wrapper: ReturnType<typeof mountAdminList>, label: string) {
  return wrapper.findAll('.schedule-admin-tab').find((btn) => btn.text().includes(label))!
}

describe('SchedulesListView (admin tabs)', () => {
  beforeEach(() => {
    routeState.path = '/admin/schedules'
    routeState.meta = { realm: 'admin' }
    routeState.query = {}
    mocks.listScheduleTasks.mockReset()
  })

  it('defaults to the admin tab: shows platform tasks in any state, without owner column or user search', async () => {
    const disabledAdminTask = { ...adminTask, id: 'task-admin-2', name: '平台备份任务', enabled: false }
    mocks.listScheduleTasks.mockResolvedValue({
      data: { items: [adminTask, disabledAdminTask], total: 2 },
    })
    const wrapper = mountAdminList()
    await flushPromises()

    expect(mocks.listScheduleTasks).toHaveBeenCalledWith(1, 50, true, '', 'admin', undefined, undefined)
    expect(wrapper.text()).toContain('管理员任务')
    expect(wrapper.text()).toContain('用户任务')
    expect(wrapper.text()).toContain('平台巡检任务')
    expect(wrapper.text()).toContain('平台备份任务')
    expect(wrapper.text()).not.toContain('归属')
    expect(wrapper.find('.user-search').exists()).toBe(false)
  })

  it('switches to user tab: requests enabled user tasks, shows owner column and search box', async () => {
    mocks.listScheduleTasks
      .mockResolvedValueOnce({ data: { items: [adminTask], total: 1 } })
      .mockResolvedValueOnce({ data: { items: [baseTask], total: 1 } })
    const wrapper = mountAdminList()
    await flushPromises()

    await findAdminTab(wrapper, '用户任务').trigger('click')
    await flushPromises()

    expect(mocks.listScheduleTasks).toHaveBeenLastCalledWith(1, 50, true, '', 'user', true, undefined)
    expect(wrapper.text()).toContain('归属')
    expect(wrapper.text()).toContain('用户 · 林小满')
    expect(wrapper.text()).toContain('每天提醒我喝水')
    expect(wrapper.text()).not.toContain('平台巡检任务')
    expect(wrapper.find('.user-search').exists()).toBe(true)
  })

  it('searches user tasks by user ID / username keyword only on the user tab', async () => {
    mocks.listScheduleTasks.mockResolvedValue({ data: { items: [], total: 0 } })
    const wrapper = mountAdminList()
    await flushPromises()

    await findAdminTab(wrapper, '用户任务').trigger('click')
    await flushPromises()
    mocks.listScheduleTasks.mockClear()

    const input = wrapper.find('.user-search')
    expect(input.exists()).toBe(true)
    await input.setValue('43113740')
    await input.trigger('keyup.enter')
    await flushPromises()

    expect(mocks.listScheduleTasks).toHaveBeenCalledWith(1, 50, true, '', 'user', true, '43113740')
    expect(wrapper.text()).toContain('没有匹配的定时任务')
  })

  it('keeps tabs hidden for user-side context and does not pass admin scope', async () => {
    routeState.path = '/schedules'
    routeState.meta = {}
    mocks.listScheduleTasks.mockResolvedValue({ data: { items: [baseTask], total: 1 } })
    const wrapper = mountAdminList()
    await flushPromises()

    expect(mocks.listScheduleTasks).toHaveBeenCalledWith(1, 20, false, '', undefined, undefined, undefined)
    expect(wrapper.find('.schedule-admin-tabs').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('归属')
    expect(wrapper.find('.user-search').exists()).toBe(false)
  })
})
