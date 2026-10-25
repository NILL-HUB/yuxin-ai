import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { CREDENTIAL_STORAGE_KEY, type CredentialLike } from '@/shared/utils/auth'
import { restoreCredentialFromDesktop, syncCredentialToDesktop } from '@/shared/utils/desktop-credential-sync'
import storage from '@/shared/utils/storage'

const bridge = {
  getCredential: vi.fn().mockResolvedValue('desktop-token'),
  setCredential: vi.fn().mockResolvedValue(undefined),
  clearCredential: vi.fn().mockResolvedValue(undefined),
}

describe('desktop credential sync', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    Object.defineProperty(window, 'yujianwoDesktop', { value: bridge, configurable: true })
  })

  afterEach(() => {
    Object.defineProperty(window, 'yujianwoDesktop', { value: undefined, configurable: true })
  })

  it('does nothing in web runtime without yujianwoDesktop', async () => {
    Object.defineProperty(window, 'yujianwoDesktop', { value: undefined, configurable: true })

    storage.set(CREDENTIAL_STORAGE_KEY, { access_token: 'web-token', expire_at: 0 })
    await restoreCredentialFromDesktop()
    expect(bridge.getCredential).not.toHaveBeenCalled()

    await syncCredentialToDesktop({ access_token: 'web-token', expire_at: 0 })
    expect(bridge.setCredential).not.toHaveBeenCalled()
  })

  it('overrides a stale local token with the desktop credential', async () => {
    // 实测死循环：localStorage 残留旧 token（多已被吊销）→ UI 用它发请求 → 401 →
    // 反过来清掉主进程里有效的新凭证。故主进程凭证为准，不一致即覆盖。
    storage.set(CREDENTIAL_STORAGE_KEY, { access_token: 'stale-local-token', expire_at: 0 })
    bridge.getCredential.mockResolvedValueOnce('desktop-token')

    await restoreCredentialFromDesktop()

    expect(storage.get<CredentialLike | null>(CREDENTIAL_STORAGE_KEY, null)?.access_token).toBe(
      'desktop-token',
    )
  })

  it('is idempotent when local token equals the desktop credential', async () => {
    storage.set(CREDENTIAL_STORAGE_KEY, { access_token: 'desktop-token', expire_at: 123 })
    bridge.getCredential.mockResolvedValueOnce('desktop-token')

    await restoreCredentialFromDesktop()

    const credential = storage.get<CredentialLike | null>(CREDENTIAL_STORAGE_KEY, null)
    expect(credential?.access_token).toBe('desktop-token')
    expect(credential?.expire_at).toBe(123)  // 未被改写
  })

  it('restores token from desktop bridge and treats it as long-lived', async () => {
    await restoreCredentialFromDesktop()

    const credential = storage.get<CredentialLike | null>(CREDENTIAL_STORAGE_KEY, null)
    expect(credential?.access_token).toBe('desktop-token')
    expect(credential?.expire_at).toBeGreaterThan(Math.floor(Date.now() / 1000))
  })

  it('keeps local expire_at when restoring an expired-flagged credential', async () => {
    storage.set(CREDENTIAL_STORAGE_KEY, { access_token: '', expire_at: 0 })
    bridge.getCredential.mockResolvedValueOnce('desktop-token')

    await restoreCredentialFromDesktop()

    const credential = storage.get<CredentialLike | null>(CREDENTIAL_STORAGE_KEY, null)
    expect(credential?.access_token).toBe('desktop-token')
    expect(credential?.expire_at).toBeGreaterThan(Math.floor(Date.now() / 1000))
  })

  it('does not restore when the desktop has no stored token', async () => {
    bridge.getCredential.mockResolvedValueOnce(null)

    await restoreCredentialFromDesktop()

    expect(storage.get<CredentialLike | null>(CREDENTIAL_STORAGE_KEY, null)).toBeNull()
  })

  it('sets credential in the desktop bridge on update', async () => {
    await syncCredentialToDesktop({ access_token: 'new-token', expire_at: 0 })

    expect(bridge.setCredential).toHaveBeenCalledWith('new-token')
    expect(bridge.clearCredential).not.toHaveBeenCalled()
  })

  it('clears the desktop bridge when credential is emptied', async () => {
    await syncCredentialToDesktop({ access_token: '', expire_at: 0 })

    expect(bridge.clearCredential).toHaveBeenCalled()
    expect(bridge.setCredential).not.toHaveBeenCalled()
  })
})
