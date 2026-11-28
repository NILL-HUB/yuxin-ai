/**
 * 账号注册前端预校验（单一权威）。
 *
 * 用户名规则与后端 `AccountService.USERNAME_PATTERN` 一致：3-32 位大小写字母/数字。
 * 密码规则复用 `password-policy.ts`（与后端 `password_pattern` 同源），不要在这里再写一份。
 *
 * 前端只做「提前拦截 + 可读提示」，最终仍由后端校验；两边规则必须同步，
 * 否则会出现「按钮可点、提交后被后端拒绝」的割裂体验。
 */
export const USERNAME_PATTERN = /^[A-Za-z0-9]{3,32}$/

export const isUsernameValid = (value: string): boolean =>
  USERNAME_PATTERN.test(String(value || '').trim())
