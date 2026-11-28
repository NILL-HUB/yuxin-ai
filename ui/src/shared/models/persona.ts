/** 合伙人分身：用户端创作/市场/调用 + 管理端审核/能力包。 */

export type PersonaMethodology = {
  goal: string
  scenarios: string[]
  not_scenarios: string[]
  steps: string[]
  rules: string[]
  inputs: string
  outputs: string
  prompt_append?: string
  flow?: Array<{ step: string; capability?: string; output?: string }>
  examples: Array<{ input: string; output: string }>
}

export type PersonaCapabilitySummary = {
  key: string
  name: string
  description: string
  icon: string
  risk_level: 'safe' | 'medium' | 'high'
  tools?: Array<Record<string, unknown>>
}

export type PersonaStatus = 'draft' | 'pending_review' | 'published' | 'rejected' | 'offline'
export type PersonaVisibility = 'cold' | 'normal' | 'boosted' | 'demoted'

export type PersonaSummary = {
  id: string
  app_id: string
  name: string
  description: string
  icon: string
  status: PersonaStatus
  visibility: PersonaVisibility
  price_credits: number
  quality_score: number
  total_calls: number
  total_revenue_credits: number
  review_note: string
  creator_name: string
  creator_avatar: string
  published_at: number | null
  created_at: number | null
  updated_at: number | null
}

export type PersonaDetail = PersonaSummary & {
  methodology: PersonaMethodology
  capabilities: PersonaCapabilitySummary[]
  capability_keys: string[]
  knowledge_base_ids?: string[]
  skill_ids?: string[]
  workflow_ids?: string[]
  opening_statement: string
  opening_questions: string[]
  current_version: number
  draft_version: number
  has_draft: boolean
  published_version: number
  is_owner: boolean
}

export type PersonaSkill = {
  skill_id: string
  name: string
  description: string
  maturity: number
  use_count: number
  required_tools: string[]
  suggested_capability_keys: string[]
}

export type PersonaConfig = {
  enabled: boolean
  min_price_credits: number
  max_price_credits: number
  platform_fee_percent: number
  auto_publish_safe: boolean
  cold_start_calls: number
  max_calls_per_day: number
}

export type PersonaCapabilityCatalogItem = {
  key: string
  name: string
  description: string
  icon: string
  risk_level: 'safe' | 'medium' | 'high'
}

export type PersonaAdminCapability = PersonaCapabilityCatalogItem & {
  tools: Array<Record<string, unknown>>
  allowed_for_persona: boolean
  enabled: boolean
  sort_order: number
}

export type PersonaChatResult = {
  answer: string
  status: string
  listing_id: string
  version: number
  call_id?: string
  credits_charged: number
  creator_credits?: number
  price_credits?: number
}

export type PersonaRevenue = {
  total_calls: number
  total_revenue_credits: number
  last_30d_calls: number
  last_30d_success: number
  last_30d_revenue_credits: number
  last_30d_rating_count: number
  last_30d_rating_up_ratio: number
  recent_calls: Array<{
    id: string
    status: string
    credits_charged: number
    creator_credits: number
    rating: number
    query_preview: string
    created_at: number | null
  }>
}

export type PersonaVersionSummary = {
  version: number
  status: string
  price_credits: number
  changelog: string
  created_at: number | null
  published_at: number | null
}

export type PersonaCreatePayload = {
  name: string
  description: string
  methodology: PersonaMethodology
  capability_keys: string[]
  knowledge_base_ids: string[]
  skill_ids?: string[]
  workflow_ids?: string[]
  price_credits: number
  opening_statement?: string
  opening_questions?: string[]
  source_skill_id?: string
}
