// Agent 创建提案（PC 管理端审批入口；移动端收件箱与这里共用同一后端接口）。
import type { BaseResponse } from '@/shared/models/base'
import { get, post } from '@/shared/utils/request'

export interface AgentCreationProposal {
  id: string
  status: string
  proposer_agent: string
  account_id: string
  requirement: string
  capability_fingerprint: Record<string, unknown>
  similar_agents: Array<Record<string, unknown>>
  draft_config: Record<string, unknown>
  created_app_id: string
  reviewed_by: string
  review_comment: string
  reviewed_at: number
  failure_reason: string
  created_at: number
}

export interface AgentProposalPage {
  list: AgentCreationProposal[]
  paginator: {
    total_record: number
    current_page: number
    page_size: number
    total_page: number
  }
}

export const listAgentProposals = (params?: {
  status?: string
  current_page?: number
  page_size?: number
}) => get<BaseResponse<AgentProposalPage>>('/admin/agent-proposals', { params })

export const approveAgentProposal = (proposalId: string, comment = '') =>
  post(`/admin/agent-proposals/${encodeURIComponent(proposalId)}/approve`, {
    body: { comment },
  })

export const rejectAgentProposal = (proposalId: string, comment = '') =>
  post(`/admin/agent-proposals/${encodeURIComponent(proposalId)}/reject`, {
    body: { comment },
  })
