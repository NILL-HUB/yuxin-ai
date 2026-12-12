import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  post: vi.fn(),
  isNativeApp: vi.fn(() => true),
}))

vi.mock('@/shared/utils/request', () => ({
  post: mocks.post,
}))

vi.mock('@/shared/utils/native-bridge', () => ({
  isNativeApp: mocks.isNativeApp,
}))

import { registerMobileDevice } from '../mobile-device-registry'

const registerWithUserAgent = async (userAgent: string) => {
  vi.stubGlobal('navigator', { userAgent })
  return registerMobileDevice()
}

describe('registerMobileDevice', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    mocks.post.mockResolvedValue({ data: {} })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('sends snake_case os fields expected by the backend', async () => {
    const result = await registerWithUserAgent(
      'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36',
    )

    expect(result.ok).toBe(true)
    const body = mocks.post.mock.calls[0][1].body
    expect(body).toMatchObject({
      platform: 'android',
      os_name: 'Android',
      os_version: '14',
    })
    // 后端契约是 os_name/os_version；camelCase 会被静默丢弃（未知平台根因）
    expect(body).not.toHaveProperty('osName')
    expect(body).not.toHaveProperty('osVersion')
  })

  it('maps iOS devices to the ios platform', async () => {
    await registerWithUserAgent(
      'Mozilla/5.0 (iPhone; CPU iPhone OS 17_2 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148',
    )

    const body = mocks.post.mock.calls[0][1].body
    expect(body.platform).toBe('ios')
    expect(body.os_name).toBe('iOS')
    expect(body.os_version).toBe('17.2')
  })

  it('keeps a readable mobile fallback for unknown user agents', async () => {
    await registerWithUserAgent('SomeEmbeddedWebView')

    const body = mocks.post.mock.calls[0][1].body
    expect(body.platform).toBe('mobile')
    expect(body.os_name).toBe('')
  })

  it('does nothing outside the native app', async () => {
    mocks.isNativeApp.mockReturnValue(false)

    const result = await registerMobileDevice()

    expect(result).toMatchObject({ ok: false, deviceId: '' })
    expect(mocks.post).not.toHaveBeenCalled()
  })
})
