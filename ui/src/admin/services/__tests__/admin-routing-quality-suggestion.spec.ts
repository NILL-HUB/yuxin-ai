import { beforeEach, describe, expect, it, vi } from 'vitest'
import { listPolicyChanges } from '@/admin/services/admin-routing-quality-suggestion'
import * as request from '@/shared/utils/request'

vi.mock('@/shared/utils/request', () => ({
  get: vi.fn(),
  post: vi.fn(),
}))

describe('admin routing quality suggestion service', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('把 policy-changes 的 {items} 归一为数组（表格 data 必须是数组）', async () => {
    vi.mocked(request.get).mockResolvedValue({
      code: 'success',
      message: 'ok',
      data: { items: [{ id: 'draft-1' }] },
    } as never)

    const resp = await listPolicyChanges()

    expect(resp.data).toEqual([{ id: 'draft-1' }])
  })

  it('后端未返回 items 时退化为空数组，避免表格迭代报错', async () => {
    vi.mocked(request.get).mockResolvedValue({
      code: 'success',
      message: 'ok',
      data: {},
    } as never)

    const resp = await listPolicyChanges()

    expect(resp.data).toEqual([])
  })
})
