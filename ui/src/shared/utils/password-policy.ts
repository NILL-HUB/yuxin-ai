/**
 * 密码强度规则（前端展示/预校验）。
 *
 * 与后端唯一权威 `api/pkg/password/password.py::password_pattern` 保持一致：
 * 6-32 位，至少一个字母 + 一个数字，允许常规符号 `._@#$%*!?-`。
 * 前端只做「提前拦截 + 可读提示」，最终仍由后端校验；两边规则必须同步，
 * 否则会出现「按钮可点、提交后被后端拒绝」的割裂体验（移动端曾只校验 6 位）。
 */
export const PASSWORD_PATTERN = /^(?=.*[a-zA-Z])(?=.*\d)[A-Za-z\d._@#$%*!?\-]{6,32}$/

export const isPasswordValid = (value: string): boolean => PASSWORD_PATTERN.test(String(value || ''))
