/**
 * 模糊提问澄清（三选一卡片）的模型与归一化。
 *
 * 后端在「召回判不出用户指哪件事」时下发 `memory_clarify_required` 帧，
 * payload 由 `MemoryRecallOutcome.clarify_payload()` 单点定义（用户端与管理端同形）：
 * `{ reason, options: [{ id, label }] }`。
 *
 * 卡片只展示 `label`；点击后发送的文本由前端按 i18n 模板拼（「关于「X」，原问题」），
 * 后端不产出任何展示文案——这与机密确认卡片同一约定。
 */
export type ClarifyOption = {
  id: string
  label: string
}

export type MemoryClarifyPrompt = {
  reason: string
  /** 本轮原始提问（后端带出），用于拼「关于「X」，原问题」 */
  query: string
  options: ClarifyOption[]
}

/** 把 SSE / 管理端帧的原始 payload 归一为卡片状态（两端共用同一形状）。 */
export const normalizeMemoryClarifyPrompt = (
  payload: Record<string, unknown>,
): MemoryClarifyPrompt | null => {
  const rawOptions = Array.isArray(payload?.options) ? payload.options : []
  const options: ClarifyOption[] = []
  for (const raw of rawOptions) {
    const record = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
    const label = String(record.label ?? '').trim()
    if (!label) continue
    options.push({
      id: String(record.id ?? String.fromCharCode(65 + options.length)),
      label,
    })
  }
  if (options.length < 2) return null
  return {
    reason: String(payload?.reason ?? 'ambiguous_query'),
    query: String(payload?.query ?? '').trim(),
    options,
  }
}
