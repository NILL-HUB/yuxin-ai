import { describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  get: vi.fn().mockResolvedValue({ data: { items: [], total: 0 } }),
}))

vi.mock('@/shared/utils/request', () => ({
  get: mocks.get,
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
}))

import { listScheduleTasks } from '../schedule-task'

describe('schedule-task service', () => {
  it('admin board forwards user keyword for user task search', async () => {
    await listScheduleTasks(1, 50, true, undefined, 'all', true, '43113740')
    expect(mocks.get).toHaveBeenLastCalledWith('/admin/schedule-tasks', {
      params: {
        page: 1,
        page_size: 50,
        scope: 'all',
        user_enabled_only: true,
        user_keyword: '43113740',
      },
    })
  })

  it('user list does not pass admin scope or enabled filter', async () => {
    await listScheduleTasks(2, 20, false)
    expect(mocks.get).toHaveBeenLastCalledWith('/schedule-tasks', {
      params: { page: 2, page_size: 20 },
    })
  })

  it('admin global board passes scope=all and user_enabled_only=true', async () => {
    await listScheduleTasks(1, 20, true, undefined, 'all', true)
    expect(mocks.get).toHaveBeenLastCalledWith('/admin/schedule-tasks', {
      params: { page: 1, page_size: 20, scope: 'all', user_enabled_only: true },
    })
  })

  it('admin view keeps agent filter alongside scope', async () => {
    await listScheduleTasks(1, 100, true, 'agent-1', 'all')
    expect(mocks.get).toHaveBeenLastCalledWith('/admin/schedule-tasks', {
      params: { page: 1, page_size: 100, agent_id: 'agent-1', scope: 'all' },
    })
  })
})
