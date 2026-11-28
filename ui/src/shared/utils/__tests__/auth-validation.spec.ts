import { describe, expect, it } from 'vitest'
import {
  isUsernameValid,
  normalizeUsername,
  USERNAME_PATTERN,
  USERNAME_MAX_LENGTH,
} from '../auth-validation'

describe('auth-validation · 用户名规则（与后端 username_policy 同源）', () => {
  it('中文/字母/数字/下划线/短横线/间隔号通过', () => {
    expect(isUsernameValid('小明')).toBe(true)
    expect(isUsernameValid('阿依古丽·买买提')).toBe(true)
    expect(isUsernameValid('张〇')).toBe(true)
    expect(isUsernameValid('abc')).toBe(true)
    expect(isUsernameValid('user123')).toBe(true)
    expect(isUsernameValid('user_name')).toBe(true)
    expect(isUsernameValid('Xiao-Ming')).toBe(true)
    expect(isUsernameValid('a'.repeat(USERNAME_MAX_LENGTH))).toBe(true)
  })

  it('过短/过长/纯数字/符号/空值不通过', () => {
    expect(isUsernameValid('a')).toBe(false)
    expect(isUsernameValid('a'.repeat(USERNAME_MAX_LENGTH + 1))).toBe(false)
    expect(isUsernameValid('12345678')).toBe(false)
    expect(isUsernameValid('user@example.com')).toBe(false)
    expect(isUsernameValid('小 明')).toBe(false)
    expect(isUsernameValid('小明😀')).toBe(false)
    expect(isUsernameValid('_小明')).toBe(false)
    expect(isUsernameValid('小明-')).toBe(false)
    expect(isUsernameValid('')).toBe(false)
    expect(isUsernameValid('   ')).toBe(false)
  })

  it('仿冒官方名称不通过（大小写不敏感）', () => {
    expect(isUsernameValid('管理员')).toBe(false)
    expect(isUsernameValid('Admin')).toBe(false)
    expect(isUsernameValid('root')).toBe(false)
    expect(isUsernameValid('小钰')).toBe(false)
  })

  it('全角字符经 NFKC 归一化后通过', () => {
    expect(normalizeUsername('ＡＢＣ１２３')).toBe('ABC123')
    expect(isUsernameValid('ＡＢＣ１２３')).toBe(true)
  })

  it('前后空白会被裁剪后再判定', () => {
    expect(isUsernameValid('  user123  ')).toBe(true)
    expect(isUsernameValid('  小明  ')).toBe(true)
  })

  it('USERNAME_PATTERN 支持中文与常见 ASCII 符号', () => {
    expect(USERNAME_PATTERN.test('abc123')).toBe(true)
    expect(USERNAME_PATTERN.test('中文用户名')).toBe(true)
    expect(USERNAME_PATTERN.test('a·b_c-1')).toBe(true)
    expect(USERNAME_PATTERN.test('a b')).toBe(false)
  })
})
