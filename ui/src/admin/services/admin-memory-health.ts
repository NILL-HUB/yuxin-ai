import { get } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'

/**
 * 记忆召回健康快照（`GET /memory/health`）。
 *
 * 为什么 admin 需要它（2026-11-14）：召回是**早启动、晚 join** 的，用户真正多等的
 * 只是 `result(budget)` 的耗时。`recall_wait.hidden_ratio` 高（wait < 100ms 的占比）
 * 说明召回已被上游（指挥官决策等 LLM 调用）完全掩盖 —— 这时优化召回延迟对用户
 * 没有收益；反之若 `exhausted_ratio` 高，说明召回被预算截断、结果可能不完整。
 */
export type MemoryRecallHealth = {
  status?: string
  version?: string
  neo4j?: string
  pgvector?: string
  redis?: string
  recall?: {
    samples?: number
    p50_ms?: number
    p95_ms?: number
    timeout_rate?: number
    empty_rate?: number
    by_intent?: Record<string, number>
    rerank_degraded?: number
  }
  recall_wait?: {
    samples?: number
    wait_p50_ms?: number
    wait_p95_ms?: number
    hidden_ratio?: number
    exhausted_ratio?: number
    deep_recall_count?: number
  }
}

export const getMemoryRecallHealth = async (): Promise<MemoryRecallHealth> => {
  const response = await get<BaseResponse<MemoryRecallHealth>>('/memory/health')
  return response.data
}
