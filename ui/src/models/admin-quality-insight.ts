export interface AdminTaskQualityOverview {
  total: number
  by_outcome: Record<string, number>
  resolution_rate: number
  unresolved_rate: number
  failure_rate: number
  abandon_rate: number
  tool_calls: number
  tool_failures: number
  tool_failure_rate: number
  avg_latency_ms: number
  avg_tool_calls: number
  feedback_total: number
  feedback_positive: number
  feedback_negative: number
  negative_rate: number
}

export interface AdminTaskQualityTrendPoint {
  date: string
  total: number
  pending: number
  resolved: number
  unresolved: number
  failed: number
  abandoned: number
}

export interface AdminTaskQualityDistributionItem {
  key: string
  value: number
}

export interface AdminTaskQualityEpisode {
  id: string
  message_id: string
  account_id: string
  conversation_id: string
  app_id: string
  task_category: string
  task_signature: string
  outcome: string
  end_reason: string
  attribution: string
  tool_calls: number
  tool_failures: number
  tool_blocked: number
  subtask_total: number
  subtask_failed: number
  latency_ms: number
  total_token_count: number
  total_price: number
  user_reaction: Record<string, unknown>
  created_at: number
}

export interface AdminPaginator {
  total_record: number
  current_page: number
  page_size: number
  total_page: number
}

export interface AdminTaskQualityEpisodePage {
  list: AdminTaskQualityEpisode[]
  paginator: AdminPaginator
}

export interface AdminMessageFeedbackItem {
  id: string
  account_id: string
  conversation_id: string
  message_id: string
  rating: string
  reason: string
  comment: string
  created_at: number
}

export interface AdminMessageFeedbackPage {
  list: AdminMessageFeedbackItem[]
  paginator: AdminPaginator
}
