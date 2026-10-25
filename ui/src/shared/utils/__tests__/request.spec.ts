import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { get, post } from '@/shared/utils/request'

const { routerPush } = vi.hoisted(() => ({
  routerPush: vi.fn().mockResolvedValue(undefined),
}))

vi.mock('@/router', () => ({
  default: {
    currentRoute: {
      value: {
        name: 'pages-home',
        fullPath: '/home',
      },
    },
    push: routerPush,
  },
}))

describe('request utils', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('uses stored credentials safely when no active pinia exists', async () => {
    localStorage.setItem(
      'credential',
      JSON.stringify({
        access_token: 'stored-token',
        expire_at: Math.floor(Date.now() / 1000) + 3600,
      }),
    )

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          code: 'success',
          message: 'ok',
          data: { ok: true },
        }),
        {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        },
      ),
    )
    vi.stubGlobal('fetch', fetchMock)

    const response = await post<{ data: { ok: boolean } }>('/notifications/test-1/read')

    expect(response.data.ok).toBe(true)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [, requestInit] = fetchMock.mock.calls[0]
    const headers = requestInit?.headers as Headers
    expect(headers.get('Authorization')).toBe('Bearer stored-token')
  })

  it('uses stored admin credentials for admin api requests instead of customer credentials', async () => {
    localStorage.setItem(
      'credential',
      JSON.stringify({
        access_token: 'customer-token',
        expire_at: Math.floor(Date.now() / 1000) + 3600,
      }),
    )
    localStorage.setItem(
      'admin_credential',
      JSON.stringify({
        access_token: 'admin-token',
        expire_at: Math.floor(Date.now() / 1000) + 3600,
      }),
    )

    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          code: 'success',
          message: 'ok',
          data: { email: 'root@example.com' },
        }),
        {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        },
      ),
    )
    vi.stubGlobal('fetch', fetchMock)

    const response = await get<{ data: { email: string } }>('/admin/auth/me')

    expect(response.data.email).toBe('root@example.com')
    const [, requestInit] = fetchMock.mock.calls[0]
    const headers = requestInit?.headers as Headers
    expect(headers.get('Authorization')).toBe('Bearer admin-token')
  })
})

// ── 无 token 的 401 不得清除凭证（2026-10-13 桌面端冷启动竞态） ──────────────
//
// 背景：桌面端冷启动时 UI 首批请求可能早于「主进程凭证回填 localStorage」发出，
// 带空 token → 401 → 触发登出逻辑 → 把主进程 safeStorage 里的**有效**凭证
// 一并删除并吊销本机设备（实测：credential.bin 被删、设备变 revoked）。
// 语义边界：只有「确实带了 token 的请求收到 401」才代表凭证失效。
describe('unauthorized handling with and without token', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('does not clear the desktop credential when the request carried no token', async () => {
    const clearCredential = vi.fn()
    const bridge = {
      getCredential: vi.fn().mockResolvedValue(null),
      setCredential: vi.fn().mockResolvedValue(true),
      clearCredential,
    }
    Object.defineProperty(window, 'yujianwoDesktop', { value: bridge, configurable: true })
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ code: 401, message: 'unauthorized', data: {} }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )

    await expect(post('/account/anything', {})).rejects.toBeTruthy()
    expect(clearCredential).not.toHaveBeenCalled()

    Reflect.deleteProperty(window, 'yujianwoDesktop')
  })
})
