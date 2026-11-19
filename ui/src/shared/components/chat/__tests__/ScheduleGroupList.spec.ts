import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ScheduleGroupList from '@/shared/components/chat/ScheduleGroupList.vue'
import type { ScheduleGroup } from '@/shared/models/conversation'

const buildGroup = (index: number): ScheduleGroup => ({
  schedule_task_id: `task-${index}`,
  task_name: `Task ${index}`,
  trigger_type: 'cron',
  cron_humanized: '每天 09:00',
  enabled: true,
  task_deleted: false,
  run_count: index,
  last_run_at: 0,
  dates: [],
})

const mountList = (groups: ScheduleGroup[], props: Record<string, unknown> = {}) =>
  mount(ScheduleGroupList, {
    props: { groups, ...props },
    global: {
      stubs: {
        IconSchedule: true,
        IconDown: true,
        IconUp: true,
        IconCalendar: true,
      },
    },
  })

describe('ScheduleGroupList', () => {
  it('caps the task cards at five and expands/collapses the rest', async () => {
    const wrapper = mountList(Array.from({ length: 7 }, (_item, index) => buildGroup(index + 1)))
    await flushPromises()

    expect(wrapper.findAll('.group-head')).toHaveLength(5)

    await wrapper.get('[data-testid="schedule-group-list-more"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.group-head')).toHaveLength(7)

    await wrapper.get('[data-testid="schedule-group-list-less"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.group-head')).toHaveLength(5)
  })

  it('collapses and expands the whole section by clicking its header', async () => {
    const wrapper = mountList(Array.from({ length: 3 }, (_item, index) => buildGroup(index + 1)), {
      showHeader: true,
    })
    await flushPromises()

    const header = wrapper.get('[data-testid="schedule-group-list-toggle"]')
    expect(header.attributes('aria-expanded')).toBe('true')
    expect(wrapper.findAll('.group-head')).toHaveLength(3)

    await header.trigger('click')
    await flushPromises()

    expect(header.attributes('aria-expanded')).toBe('false')
    expect(wrapper.findAll('.group-head')).toHaveLength(0)
    expect(wrapper.text()).toContain('3 条')

    await header.trigger('click')
    await flushPromises()

    expect(wrapper.findAll('.group-head')).toHaveLength(3)
  })

  it('does not render a header when showHeader is false', async () => {
    const wrapper = mountList([buildGroup(1)])
    await flushPromises()

    expect(wrapper.find('[data-testid="schedule-group-list-toggle"]').exists()).toBe(false)
  })
})
