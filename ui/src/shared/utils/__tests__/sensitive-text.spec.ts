import { describe, expect, it } from 'vitest'
import { containsSensitiveText, maskSensitiveText } from '@/shared/utils/sensitive-text'

describe('sensitive-text', () => {
  it('detects and masks an email address', () => {
    const text = '我的邮箱是 demo@example.com'
    expect(containsSensitiveText(text)).toBe(true)
    expect(maskSensitiveText(text)).toContain('[邮箱已隐藏]')
    expect(maskSensitiveText(text)).not.toContain('demo@example.com')
  })

  it('detects and masks a phone number', () => {
    const text = '手机号 13800138000'
    expect(containsSensitiveText(text)).toBe(true)
    expect(maskSensitiveText(text)).toContain('[手机号已隐藏]')
  })

  it('masks password statements', () => {
    const text = '我的密码是 abc12345'
    expect(containsSensitiveText(text)).toBe(true)
    expect(maskSensitiveText(text)).not.toContain('abc12345')
  })

  it('leaves ordinary text untouched', () => {
    const text = '今天想整理一下项目文档'
    expect(containsSensitiveText(text)).toBe(false)
    expect(maskSensitiveText(text)).toBe(text)
  })
})
