/**
 * 自进化观测页的纯展示工具：汇总指标、解决率、相对时间与筛选匹配。
 *
 * 与视图解耦、不读 DOM / 全局状态，便于单测。时间口径：后端返回的
 * `last_evolved_at` 是 naive UTC ISO（无时区后缀），必须按 UTC 解析，
 * 否则浏览器会当成本地时间、整体偏 8 小时。
 */

import type { AgentEvolutionItem } from '@/shared/services/admin-agent-evolution'

// 相对时间与 naive UTC 解析已抽到 admin/utils/relative-time（工具目录等页面共用）
export {
  parseNaiveUtcMs,
  relativePartsFromIso as relativeTimeParts,
  type RelativeTimeParts,
} from './relative-time'

export type EvolutionFilter = 'all' | 'published' | 'draft' | 'error'

export type EvolutionSummary = {
  managed: number
  published: number
  episodes: number
  evolutions: number
  resolved: number
  failed: number
  resolveRate: number | null
  latestEvolvedAt: string | null
}

/** 解决率：成功 /（成功 + 失败），无样本返回 null（展示为「暂无数据」）。 */
export const resolveRateOf = (resolved: number, failed: number): number | null => {
  const total = (resolved || 0) + (failed || 0)
  if (total <= 0) return null
  return Math.round(((resolved || 0) / total) * 1000) / 10
}

/** 汇总所有签名：沉淀数、发布数、样本、进化次数、解决率与最近进化时间。 */
export const summarizeEvolution = (items: AgentEvolutionItem[]): EvolutionSummary => {
  let published = 0
  let episodes = 0
  let evolutions = 0
  let resolved = 0
  let failed = 0
  let latestEvolvedAt: string | null = null
  for (const item of items || []) {
    if (item.status === 'published') published += 1
    episodes += item.episodes || 0
    evolutions += item.evolution_count || 0
    resolved += item.resolved || 0
    failed += item.failed || 0
    if (item.last_evolved_at && (!latestEvolvedAt || item.last_evolved_at > latestEvolvedAt)) {
      latestEvolvedAt = item.last_evolved_at
    }
  }
  return {
    managed: items.length,
    published,
    episodes,
    evolutions,
    resolved,
    failed,
    resolveRate: resolveRateOf(resolved, failed),
    latestEvolvedAt,
  }
}

/** 筛选：全部 / 已发布 / 未发布（草稿）/ 有异常（最近一次进化报错）。 */
export const matchesEvolutionFilter = (
  item: AgentEvolutionItem,
  filter: EvolutionFilter,
): boolean => {
  if (filter === 'published') return item.status === 'published'
  if (filter === 'draft') return item.status !== 'published'
  if (filter === 'error') return Boolean(String(item.last_error || '').trim())
  return true
}

/** 搜索：App 名、任务签名、分类，大小写不敏感；空关键词全部匹配。 */
export const matchesEvolutionQuery = (item: AgentEvolutionItem, query: string): boolean => {
  const keyword = String(query || '').trim().toLowerCase()
  if (!keyword) return true
  return [item.app_name, item.signature, item.category].some((value) =>
    String(value || '').toLowerCase().includes(keyword),
  )
}
