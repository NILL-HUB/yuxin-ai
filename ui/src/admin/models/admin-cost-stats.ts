/** 成本统计的时间参数：Unix 秒（后端按 naive UTC 过滤，前端传本地日边界换算值）。 */
export type CostStatsTimeRange = {
  start_at: number | string
  end_at: number | string
}

export type CostStatsOverview = {
  total_credits: number
  total_requests: number
  avg_cost_per_request: number
  total_input_tokens: number
  total_output_tokens: number
}

export type CostStatsDimensionItem = {
  name: string
  total_credits: number
  request_count: number
  avg_credits: number
  percentage: number
}

export type CostStatsByDimension = {
  dimension: string
  items: CostStatsDimensionItem[]
  total_credits: number
}

export type CostStatsTimeseriesPoint = {
  timestamp: number
  total_credits: number
  request_count: number
}

export type CostStatsTimeseries = {
  granularity: string
  points: CostStatsTimeseriesPoint[]
}

export type CostStatsFilters = CostStatsTimeRange

export type CostStatsDimensionFilters = CostStatsTimeRange & {
  dimension: string
  limit: number
}

export type CostStatsTimeseriesFilters = CostStatsTimeRange & {
  granularity: string
  /** 时区偏移（分钟，UTC 东为正）：日/小时分桶按本地自然日对齐。 */
  tz_offset_minutes: number
}
