import { describe, expect, it } from 'vitest'

import { getUserFacingErrorMessage } from '@/shared/utils/error'

const FALLBACK = '登录失败'
const NETWORK = '网络连接异常，请稍后重试'

describe('getUserFacingErrorMessage', () => {
  it('maps browser CORS/network failures to the localized message', () => {
    // 浏览器原生 TypeError（CORS 被拦 / 断网 / 域名不可达）
    expect(getUserFacingErrorMessage(new TypeError('Failed to fetch'), FALLBACK, NETWORK)).toBe(
      NETWORK,
    )
    expect(getUserFacingErrorMessage(new Error('Load failed'), FALLBACK, NETWORK)).toBe(NETWORK)
    expect(getUserFacingErrorMessage(new Error('NetworkError'), FALLBACK, NETWORK)).toBe(NETWORK)
    expect(getUserFacingErrorMessage(new Error('timeout of 8000ms exceeded'), FALLBACK, NETWORK)).toBe(
      NETWORK,
    )
  })

  it('hides stack traces behind the fallback', () => {
    expect(
      getUserFacingErrorMessage(new Error('Traceback (most recent call last)'), FALLBACK, NETWORK),
    ).toBe(FALLBACK)
  })

  it('keeps business error messages untouched', () => {
    expect(getUserFacingErrorMessage(new Error('密码错误'), FALLBACK, NETWORK)).toBe('密码错误')
    expect(getUserFacingErrorMessage(new Error('账号不存在'), FALLBACK, NETWORK)).toBe('账号不存在')
  })

  it('falls back when the error carries no message', () => {
    expect(getUserFacingErrorMessage(null, FALLBACK, NETWORK)).toBe(FALLBACK)
    expect(getUserFacingErrorMessage(new Error(''), FALLBACK, NETWORK)).toBe(FALLBACK)
  })
})
