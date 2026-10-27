import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/shared/utils/request', () => ({
  get: vi.fn(),
}))

import {
  getStorageUsage,
  listStorageKnowledgeBases,
  resolveUpgradeUrl,
} from '@/shared/services/storage-usage'
import * as request from '@/shared/utils/request'

describe('storage usage service', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('调 GET /space/storage/usage 并返回用量概览', async () => {
    vi.mocked(request.get).mockResolvedValue({
      code: 'success',
      message: '',
      data: {
        total_bytes: 100,
        used_bytes: 30,
        remaining_bytes: 70,
        usage_percent: 30.0,
      },
    } as never)

    const resp = await getStorageUsage()

    expect(request.get).toHaveBeenCalledWith('/space/storage/usage')
    expect(resp.data.usage_percent).toBe(30.0)
    expect(resp.data.remaining_bytes).toBe(70)
  })

  it('调 GET /space/storage/knowledge-bases 并透传分页参数', async () => {
    vi.mocked(request.get).mockResolvedValue({
      code: 'success',
      message: '',
      data: { items: [], total: 0, page: 2, page_size: 10 },
    } as never)

    await listStorageKnowledgeBases({ page: 2, page_size: 10, search_word: 'A' })

    expect(request.get).toHaveBeenCalledWith('/space/storage/knowledge-bases', {
      params: { page: 2, page_size: 10, search_word: 'A' },
    })
  })

  it('扩容跳转指向会员中心', () => {
    expect(resolveUpgradeUrl()).toBe('/membership')
  })
})