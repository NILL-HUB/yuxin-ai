import { beforeEach, describe, expect, it, vi } from 'vitest'

import { getClientDownloads } from '@/shared/services/client-downloads'
import * as request from '@/shared/utils/request'

vi.mock('@/shared/utils/request', () => ({
  get: vi.fn(),
}))

describe('client-downloads service', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('loads public download info from /client-downloads', async () => {
    const payload = {
      enabled: true,
      desktop: { available: true, url: 'https://cdn.example.com/setup.exe', version: '0.1.51', size: 1, source: 'config' },
      android: { available: false, url: '', version: '', size: 0, source: '' },
    }
    vi.mocked(request.get).mockResolvedValue({ data: payload, message: 'ok' })

    const response = await getClientDownloads()

    expect(request.get).toHaveBeenCalledWith('/client-downloads')
    expect(response.data?.desktop.url).toBe('https://cdn.example.com/setup.exe')
  })
})
