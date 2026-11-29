/**
 * 备案展示拼装规则（单一权威）单测。
 *
 * 关键不变量：ICP 的网站序号（如 `-5`）必须排在「号」**之后**，
 * 与工信部备案系统显示的字符串逐字一致；漏掉或放错位置会被判定为
 * 「备案号与登记不符」。
 */
import { describe, expect, it } from 'vitest'
import { formatFilingNumber } from '@/shared/hooks/use-site-filing'

describe('formatFilingNumber', () => {
  it('拼出与备案系统一致的 ICP 文案（序号在「号」之后）', () => {
    expect(
      formatFilingNumber({ label: '赣ICP备', number: '2024039481', sequence: '-5' }),
    ).toBe('赣ICP备2024039481号-5')
  })

  it('无序号时不追加空后缀', () => {
    expect(formatFilingNumber({ label: '赣ICP备', number: '2024039481' })).toBe(
      '赣ICP备2024039481号',
    )
    expect(
      formatFilingNumber({ label: '赣ICP备', number: '2024039481', sequence: '' }),
    ).toBe('赣ICP备2024039481号')
  })

  it('公安备案不带序号', () => {
    expect(
      formatFilingNumber({ label: '赣公网安备', number: '36050202000674' }),
    ).toBe('赣公网安备36050202000674号')
  })

  it('编号为空时整体不渲染（前端据空串隐藏该入口）', () => {
    expect(formatFilingNumber({ label: '赣ICP备', number: '', sequence: '-5' })).toBe('')
  })

  it('两端的空白被裁剪，不产生多余空格', () => {
    expect(
      formatFilingNumber({ label: ' 赣ICP备 ', number: ' 2024039481 ', sequence: ' -5 ' }),
    ).toBe('赣ICP备2024039481号-5')
  })
})
