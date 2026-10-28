import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  postToolConfirmationCancel,
  postToolConfirmationConfirm,
} from '@/shared/services/tool-confirmation'
import * as request from '@/shared/utils/request'

vi.mock('@/shared/utils/request', () => ({
  get: vi.fn(),
  post: vi.fn(),
}))

describe('tool confirmation service', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('posts confirm URL without visitor param', async () => {
    vi.mocked(request.post).mockResolvedValue({ data: {} } as never)

    await postToolConfirmationConfirm('conf-1')

    expect(request.post).toHaveBeenCalledWith('/tool-confirmations/conf-1/confirm', {
      body: { remember: false },
    })
  })

  it('posts cancel URL without visitor param', async () => {
    vi.mocked(request.post).mockResolvedValue({ data: {} } as never)

    await postToolConfirmationCancel('conf-2')

    expect(request.post).toHaveBeenCalledWith('/tool-confirmations/conf-2/cancel')
  })
})
