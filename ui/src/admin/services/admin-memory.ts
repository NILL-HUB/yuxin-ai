import { get, post } from '@/shared/utils/request'
import type {
  ClusterSubgraph,
  MemoryGraphData,
  MemoryDetail,
} from '@/shared/models/memory-graph'
import type { BaseResponse } from '@/shared/models/base'

export type AdminMemoryOwnerType = 'self' | 'user' | 'agent'

export type AdminMemoryOwnerParams = {
  owner_type: AdminMemoryOwnerType
  account_id?: string
  agent_id?: string
}

export const getAdminMemoryGraph = async (params: AdminMemoryOwnerParams) => {
  const response = await get<BaseResponse<MemoryGraphData>>('/admin/memory/graph', { params })
  return response.data
}

export const getAdminMemoryCluster = async (
  clusterType: string,
  params: AdminMemoryOwnerParams,
) => {
  const response = await get<BaseResponse<ClusterSubgraph>>(
    `/admin/memory/graph/cluster/${encodeURIComponent(clusterType)}`,
    { params },
  )
  return response.data
}

export const getAdminMemoryDetail = async (
  memoryId: string,
  params: AdminMemoryOwnerParams,
) => {
  const response = await get<BaseResponse<MemoryDetail>>(
    `/admin/memory/nodes/${encodeURIComponent(memoryId)}`,
    { params },
  )
  return response.data
}

export const decayAdminMemory = async (
  memoryId: string,
  decayFactor: number,
  params: AdminMemoryOwnerParams,
) => {
  const response = await post<BaseResponse<{ success: boolean; new_weight: number }>>(
    `/admin/memory/nodes/${encodeURIComponent(memoryId)}/decay`,
    { body: { decay_factor: decayFactor }, params },
  )
  return response.data
}
