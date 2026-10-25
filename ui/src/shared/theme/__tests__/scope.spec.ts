import { beforeEach, describe, expect, it, vi } from 'vitest'

describe('theme scopes', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.resetModules()
  })

  it('persists user and admin themes under different keys', async () => {
    const theme = await import('@/shared/theme')

    theme.setThemeForScope('user', 'barbie-dark', { syncRemote: false })
    theme.setThemeForScope('admin', 'barbie', { syncRemote: false })

    expect(localStorage.getItem('yujianwo-theme')).toBe('barbie-dark')
    expect(localStorage.getItem('yujianwo-admin-theme')).toBe('barbie')
  })

  it('does not let an admin switch overwrite the user theme', async () => {
    const theme = await import('@/shared/theme')

    theme.setThemeForScope('user', 'barbie', { syncRemote: false })
    theme.setThemeForScope('admin', 'barbie-dark', { syncRemote: false })

    expect(localStorage.getItem('yujianwo-theme')).toBe('barbie')
    expect(localStorage.getItem('yujianwo-admin-theme')).toBe('barbie-dark')
    expect(theme.useThemeId('user').value).toBe('barbie')
    expect(theme.useThemeId('admin').value).toBe('barbie-dark')
  })
})
