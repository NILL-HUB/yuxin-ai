export type AgentProposalStatus = 'pending' | 'created' | 'rejected' | 'failed'

export interface AgentProposalDraftConfig {
  name?: string
  description?: string
  preset_prompt?: string
  model_config?: Record<string, unknown>
  tools?: Array<Record<string, unknown>>
  knowledge_base_ids?: string[]
  workflows?: Array<Record<string, unknown> | string>
  agent_metadata?: Record<string, unknown>
  suggest_improve_existing?: { app_id?: string; name?: string; similarity?: number }
  [key: string]: unknown
}

export interface AgentProposalSimilarAgent {
  app_id: string
  name: string
  similarity: number
}

export interface AgentProposal {
  id: string
  status: AgentProposalStatus | string
  proposer_agent: string
  account_id: string
  requirement: string
  capability_fingerprint: Record<string, unknown>
  similar_agents: AgentProposalSimilarAgent[]
  draft_config: AgentProposalDraftConfig
  created_app_id: string
  reviewed_by: string
  review_comment: string
  reviewed_at: number
  failure_reason: string
  created_at: number
}

export interface AgentProposalPage {
  list: AgentProposal[]
  paginator: {
    total_record: number
    current_page: number
    page_size: number
    total_page: number
  }
}
