import { get, post } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import type { AgentProposalPage } from '@/shared/models/admin-agent-proposals'

export const listAgentProposals = async (params?: {
  status?: string
  current_page?: number
  page_size?: number
}): Promise<AgentProposalPage> => {
  const response = await get<BaseResponse<AgentProposalPage>>('/admin/agent-proposals', {
    params,
  })
  return response.data
}

export const approveAgentProposal = async (proposalId: string, comment = '') => {
  const response = await post<BaseResponse<{ proposal_id: string; status: string; app_id: string }>>(
    `/admin/agent-proposals/${proposalId}/approve`,
    { body: { comment } },
  )
  return response.data
}

export const rejectAgentProposal = async (proposalId: string, comment = '') => {
  const response = await post<BaseResponse<{ proposal_id: string; status: string }>>(
    `/admin/agent-proposals/${proposalId}/reject`,
    { body: { comment } },
  )
  return response.data
}
