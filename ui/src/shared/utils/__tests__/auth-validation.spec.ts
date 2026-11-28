import { describe, expect, it } from 'vitest'
import { isUsernameValid, USERNAME_PATTERN } from '../auth-validation'

describe('auth-validation · 用户名规则（与后端 USERNAME_PATTERN 同源）', () => {
  it('3-32 位字母/数字通过', () => {
    expect(isUsernameValid('abc')).toBe(true)
    expect(isUsernameValid('user123')).toBe(true)
    expect(isUsernameValid('A1B2C3')).toBe(true)
    expect(isUsernameValid('a'.repeat(32))).toBe(true)
  })

  it('过短/过长/含符号/空值不通过', () => {
    expect(isUsernameValid('ab')).toBe(false)
    expect(isUsernameValid('a'.repeat(33))).toBe(false)
    expect(isUsernameValid('user_name')).toBe(false)
    expect(isUsernameValid('user@example.com')).toBe(false)
    expect(isUsernameValid('')).toBe(false)
    expect(isUsernameValid('   ')).toBe(false)
  })

  it('前后空白会被裁剪后再判定', () => {
    expect(isUsernameValid('  user123  ')).toBe(true)
  })

  it('USERNAME_PATTERN 与后端规则一致（3-32 位字母数字）', () => {
    expect(USERNAME_PATTERN.test('abc123')).toBe(true)
    expect(USERNAME_PATTERN.test('中文用户名')).toBe(false)
  })
})
