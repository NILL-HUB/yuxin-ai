/** 工作流变量校验规则的纯函数工具（供 WorkflowValidationEditor 与测试共用）。 */

export type ValidationRules = Record<string, unknown>

/**
 * 返回写入某条校验规则后的新对象；值为空时删除该键。
 *
 * 空值判定覆盖编辑器能产出的所有"未填写"形态（清空输入框得到 `''`、
 * 清空数字框得到 `null`、清空枚举标签得到 `[]`）。契约读取方按
 * "key 存在即生效"处理，因此必须删除而不是写入空值，否则会出现
 * `pattern: ''` 这类规则把变量判成不合法。
 */
export function applyValidationRule(rules: ValidationRules | undefined, key: string, value: unknown): ValidationRules {
  const next: ValidationRules = { ...(rules || {}) }
  const empty =
    value === undefined || value === null || value === '' || (Array.isArray(value) && value.length === 0)
  if (empty) {
    delete next[key]
  } else {
    next[key] = value
  }
  return next
}
