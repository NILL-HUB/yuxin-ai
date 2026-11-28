/**
 * 工具目录板块的纯展示工具：目录同步状态、生命周期记录的结构化展开。
 *
 * 生命周期记录来自审计日志（before/after 两个 JSONB）；旧页面直接
 * `JSON.stringify(after)` 展示，管理员看不懂。这里把常见字段展开为
 * 「字段 → 值」，未知字段仍可折叠查看原始 JSON。
 */

export type SourceSyncState = {
  source: string
  last_synced_at: number | null
  last_error: string
  item_count: number
}

export type LatestSync = {
  source: string
  syncedAt: number | null
  error: string
  itemCount: number
}

/** 多来源里取最近一次同步（后端 stats.sources 数组）；无来源返回 null。 */
export const latestSyncOf = (sources: SourceSyncState[] | null | undefined): LatestSync | null => {
  let latest: SourceSyncState | null = null
  for (const source of sources || []) {
    if (!latest || Number(source.last_synced_at || 0) > Number(latest.last_synced_at || 0)) {
      latest = source
    }
  }
  if (!latest) return null
  return {
    source: latest.source,
    syncedAt: latest.last_synced_at ?? null,
    error: String(latest.last_error || ''),
    itemCount: Number(latest.item_count || 0),
  }
}

export type ChangeEntry = { key: string; value: unknown }

/** 审计记录 before/after 展开（忽略空值）；顺序保持后端写入顺序。 */
export const changeEntries = (data?: Record<string, unknown> | null): ChangeEntry[] =>
  Object.entries(data || {})
    .filter(([, value]) => value !== undefined && value !== null && value !== '')
    .map(([key, value]) => ({ key, value }))

export const isSweepSummary = (action: string): boolean =>
  String(action || '').endsWith('sweep_summary')

/** 扫描汇总的固定字段（catalog_stale/instances_disabled/...），dry_run 单独展示。 */
export const SWEEP_SUMMARY_KEYS = [
  'catalog_stale',
  'instances_disabled',
  'usage_warned',
  'usage_retired',
  'success_rate_flagged',
] as const

export const sweepSummaryCounts = (after?: Record<string, unknown> | null) =>
  SWEEP_SUMMARY_KEYS.map((key) => ({ key, value: Number(after?.[key] ?? 0) }))
