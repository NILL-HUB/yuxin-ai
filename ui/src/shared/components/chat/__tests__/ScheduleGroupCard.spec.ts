import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import ScheduleGroupCard from '@/shared/components/chat/ScheduleGroupCard.vue'
import type { ScheduleGroup } from '@/shared/models/conversation'

const mocks = vi.hoisted(() => ({
  runs: [] as Array<Record<string, unknown>>,
}))

vi.mock('@/shared/services/conversation', () => ({
  getScheduleGroupRuns: vi.fn(async () => ({ data: mocks.runs })),
}))

const buildGroup = (dateCount: number): ScheduleGroup => ({
  schedule_task_id: 'task-1',
  task_name: 'Task 1',
  trigger_type: 'cron',
  cron_humanized: '每天 09:00',
  enabled: true,
  task_deleted: false,
  run_count: 30,
  last_run_at: 0,
  dates: Array.from({ length: dateCount }, (_item, index) => ({
    date: `2026-10-${String(20 - index).padStart(2, '0')}`,
    count: 3,
    latest_conversation_id: `conversation-${index}`,
  })),
})

const mountCard = (group: ScheduleGroup) =>
  mount(ScheduleGroupCard, {
    props: { group },
    global: {
      stubs: {
        IconSchedule: true,
        IconDown: true,
        IconUp: true,
        IconCalendar: true,
      },
    },
  })

const expandCard = async (wrapper: ReturnType<typeof mountCard>) => {
  await wrapper.get('.group-head').trigger('click')
  await flushPromises()
}

describe('ScheduleGroupCard folding', () => {
  beforeEach(() => {
    mocks.runs = []
  })

  it('caps visible dates at five and expands/collapses the rest', async () => {
    const wrapper = mountCard(buildGroup(7))
    await expandCard(wrapper)

    expect(wrapper.findAll('.date-row')).toHaveLength(5)

    await wrapper.get('[data-testid="schedule-card-dates-more"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.date-row')).toHaveLength(7)

    await wrapper.get('[data-testid="schedule-card-dates-less"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.date-row')).toHaveLength(5)
  })

  it('caps runs per date at eight and expands/collapses the rest', async () => {
    mocks.runs = Array.from({ length: 12 }, (_item, index) => ({
      conversation_id: `conversation-run-${index}`,
      name: `Run ${index}`,
      created_at: 1_760_000_000 + index,
      human_message: 'hello',
      ai_message: 'world',
    }))

    const wrapper = mountCard(buildGroup(1))
    await expandCard(wrapper)

    await wrapper.get('.date-row').trigger('click')
    await flushPromises()

    expect(wrapper.findAll('.run-row')).toHaveLength(8)

    await wrapper.get('[data-testid="schedule-card-runs-more"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.run-row')).toHaveLength(12)

    await wrapper.get('[data-testid="schedule-card-runs-less"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('.run-row')).toHaveLength(8)
  })
})
