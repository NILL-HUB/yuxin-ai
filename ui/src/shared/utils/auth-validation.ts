/**
 * 账号注册前端预校验（单一权威）。
 *
 * 用户名规则与后端 `internal/lib/username_policy.py` 一致：支持中文、字母、数字
 * 及 `_ - ·`，长度 2~24，首尾必须是中文/字母/数字，禁止纯数字与仿冒官方名称。
 * 密码规则复用 `password-policy.ts`（与后端 `password_pattern` 同源），不要在这里再写一份。
 *
 * 前端只做「提前拦截 + 可读提示」，最终仍由后端校验；两边规则必须同步，
 * 否则会出现「按钮可点、提交后被后端拒绝」的割裂体验。
 */

export const USERNAME_MIN_LENGTH = 2
export const USERNAME_MAX_LENGTH = 24

/** 与后端一致：ASCII 字母/数字/_/-、间隔号、〇、CJK 基本区与扩展A。 */
export const USERNAME_PATTERN = /^[A-Za-z0-9_\-·\u3007\u3400-\u4dbf\u4e00-\u9fff]+$/

/** 仿冒官方/系统身份的高风险名称（小写比对）。 */
export const RESERVED_USERNAMES = new Set([
  'admin',
  'administrator',
  'root',
  'system',
  'support',
  'official',
  'service',
  '客服',
  '管理员',
  '官方',
  '系统',
  '钰见我',
  '钰心',
  '钰心ai',
  '小钰',
])

const EDGE_CHAR_PATTERN = /^[A-Za-z0-9\u3007\u3400-\u4dbf\u4e00-\u9fff]$/
const CONTROL_OR_FORMAT_PATTERN =
  /[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/

export const normalizeUsername = (value: string): string =>
  String(value || '')
    .normalize('NFKC')
    .trim()

export const isUsernameValid = (value: string): boolean => {
  const normalized = normalizeUsername(value)
  if (!normalized) return false
  if (CONTROL_OR_FORMAT_PATTERN.test(normalized)) return false
  const chars = Array.from(normalized)
  if (chars.length < USERNAME_MIN_LENGTH || chars.length > USERNAME_MAX_LENGTH) return false
  if (!USERNAME_PATTERN.test(normalized)) return false
  if (!EDGE_CHAR_PATTERN.test(chars[0]) || !EDGE_CHAR_PATTERN.test(chars[chars.length - 1])) {
    return false
  }
  if (/^\d+$/.test(normalized)) return false
  if (RESERVED_USERNAMES.has(normalized.toLowerCase())) return false
  return true
}
