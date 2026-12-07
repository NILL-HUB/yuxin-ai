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

  // 与后端 text_redaction 同口径（2026-12-08 补齐）
  it('masks an 18-digit ID card (with X check digit)', () => {
    for (const text of ['身份证 110101199003071234', '身份证 11010119900307123X']) {
      expect(containsSensitiveText(text)).toBe(true)
      expect(maskSensitiveText(text)).toContain('[身份证已隐藏]')
    }
  })

  it('masks a bank card written without separators', () => {
    const text = '卡号 6222000011112222'
    expect(containsSensitiveText(text)).toBe(true)
    expect(maskSensitiveText(text)).toContain('[银行卡已隐藏]')
  })

  it('masks a bank card written with spaces or dashes', () => {
    // 旧正则 `\b\d{16,17}\b` 对分段写法完全失配（每 4 位块单独成词）
    for (const text of ['卡号 6222 0000 1111 2222', '卡号 6222-0000-1111-2222']) {
      const masked = maskSensitiveText(text)
      expect(masked).toContain('[银行卡已隐藏]')
      expect(masked).not.toContain('6222')
    }
  })

  it('does not mangle ordinary numbers', () => {
    for (const text of ['订单号 202612081234', '会议在 2026年12月8日 15:30']) {
      expect(maskSensitiveText(text)).toBe(text)
    }
  })
})
