// 会话内敏感信息打码（与后端 internal/security/text_redaction.py 同口径）。
// 目的：历史会话/实时回复中的手机号、邮箱、身份证、银行卡、密码、验证码、密钥
// 默认不直接显示；用户验证隐私密码后才展开当前消息的原文。
//
// 口径同步点（改这里必须同步改后端，反之亦然）：
// - 身份证 18 位（末位可 X）、银行卡 16/17/19 位；
// - 卡号支持分段写法（「6222 0000 1111 2222」）——旧版 `\b\d{16,17}\b`
//   对分段写法完全失配（每个 4 位块单独成词），前后端都漏脱敏过。

const PATTERNS: Array<[RegExp, string]> = [
  [/\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g, '[邮箱已隐藏]'],
  [/\b1[3-9]\d{9}\b/g, '[手机号已隐藏]'],
  [/(?<!\d)\d{17}[\dXx](?![\dXx])/g, '[身份证已隐藏]'],
  [
    /(?<!\d)(?:\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{3}|\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4,5}|\d{19}|\d{16,17}(?![\dXx]))(?!\d)/g,
    '[银行卡已隐藏]',
  ],
  [/(密码|口令|passwd|password)\s*(是|为|:|=|：)?\s*\S{4,}/gi, '$1 [已隐藏]'],
  [/(验证码|动态码|短信码|otp)\s*(是|为|:|=|：)?\s*\d{4,8}/gi, '$1 [已隐藏]'],
  [
    /(api[_ -]?key|access[_ -]?key|secret|私钥|密钥|token)\s*(是|为|:|=|：)?\s*[A-Za-z0-9_\-]{8,}/gi,
    '$1 [已隐藏]',
  ],
]

export const containsSensitiveText = (text: string): boolean => {
  const value = String(text || '')
  return PATTERNS.some(([pattern]) => {
    pattern.lastIndex = 0
    return pattern.test(value)
  })
}

export const maskSensitiveText = (text: string): string => {
  let result = String(text || '')
  for (const [pattern, replacement] of PATTERNS) {
    result = result.replace(pattern, replacement)
  }
  return result
}
