import { describe, expect, it } from 'vitest'
import { isPasswordValid } from '@/shared/utils/password-policy'

describe('isPasswordValid（与后端 password_pattern 同源）', () => {
  it('接受 6-32 位且同时含字母和数字的密码', () => {
    expect(isPasswordValid('abc123')).toBe(true)
    expect(isPasswordValid('Test123456')).toBe(true)
    expect(isPasswordValid('A1@#$%*!?-')).toBe(true)
  })

  it('拒绝没有数字或没有字母的密码', () => {
    expect(isPasswordValid('abcdef')).toBe(false)
    expect(isPasswordValid('123456')).toBe(false)
  })

  it('拒绝过短/过长密码', () => {
    expect(isPasswordValid('a1')).toBe(false)
    expect(isPasswordValid('a1' + 'x'.repeat(31))).toBe(false)
  })

  it('拒绝不支持的符号与空白', () => {
    expect(isPasswordValid('abc123;')).toBe(false)
    expect(isPasswordValid('abc 123')).toBe(false)
    expect(isPasswordValid('abc123\n')).toBe(false)
  })
})
