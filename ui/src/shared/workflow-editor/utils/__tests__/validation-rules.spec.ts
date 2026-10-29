import { describe, expect, it } from 'vitest'
import { applyValidationRule } from '../validation-rules'

describe('applyValidationRule', () => {
  it('写入规则时保留其它已有规则且不修改入参', () => {
    const source = { min_length: 2, format: 'email' }
    const next = applyValidationRule(source, 'max_length', 64)

    expect(next).toEqual({ min_length: 2, format: 'email', max_length: 64 })
    expect(source).toEqual({ min_length: 2, format: 'email' })
  })

  it('输入源为空时也能写入首条规则', () => {
    expect(applyValidationRule(undefined, 'pattern', '^\\d+$')).toEqual({ pattern: '^\\d+$' })
  })

  it.each([
    ['空字符串（清空文本/数字输入框）', ''],
    ['null（清空数字框）', null],
    ['undefined', undefined],
    ['空数组（清空枚举标签）', []],
  ])('%s 时删除该规则键而不是写入空值', (_label, value) => {
    const next = applyValidationRule({ allow_empty: true, pattern: '^a$' }, 'pattern', value)

    expect(next).toEqual({ allow_empty: true })
    expect('pattern' in next).toBe(false)
  })

  it('允许值为 false / 0 的规则被保留', () => {
    expect(applyValidationRule({}, 'allow_empty', false)).toEqual({ allow_empty: false })
    expect(applyValidationRule({}, 'min', 0)).toEqual({ min: 0 })
  })
})
