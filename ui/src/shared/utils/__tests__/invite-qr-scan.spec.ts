import { describe, expect, it } from 'vitest'

import { parseInviteCode } from '@/shared/utils/invite-qr-scan'

describe('parseInviteCode', () => {
  it('accepts a bare invite code and uppercases it', () => {
    expect(parseInviteCode('tgrj4ja7')).toEqual({ code: 'TGRJ4JA7', fromUrl: false })
    expect(parseInviteCode('  NILL88  ')).toEqual({ code: 'NILL88', fromUrl: false })
  })

  it('extracts code from the shared registration URL', () => {
    // 后端 my_distribution_summary 生成的实际格式
    expect(
      parseInviteCode('https://yujianwo.com/auth/login?invite=TGRJ4JA7&mode=register'),
    ).toEqual({ code: 'TGRJ4JA7', fromUrl: true })
  })

  it('supports legacy /register links and ref/code params', () => {
    expect(parseInviteCode('https://yujianwo.com/register?invite=abcd1234')).toEqual({
      code: 'ABCD1234',
      fromUrl: true,
    })
    expect(parseInviteCode('https://yujianwo.com/x?ref=xy12z9')).toEqual({
      code: 'XY12Z9',
      fromUrl: true,
    })
    expect(parseInviteCode('https://yujianwo.com/x?code=qq88ww')).toEqual({
      code: 'QQ88WW',
      fromUrl: true,
    })
  })

  it('falls back to loose matching for non-URL text', () => {
    expect(parseInviteCode('邀请码 invite=ab12cd 请注册')).toEqual({
      code: 'AB12CD',
      fromUrl: true,
    })
  })

  it('rejects unrelated QR content', () => {
    expect(parseInviteCode('')).toBeNull()
    expect(parseInviteCode('https://example.com/about')).toBeNull()
    expect(parseInviteCode('hello world')).toBeNull()
    // 过短/非法字符不算邀请码
    expect(parseInviteCode('ab')).toBeNull()
    expect(parseInviteCode('https://x.com/auth/login?invite=a')).toBeNull()
  })
})
