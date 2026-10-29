// 自进化概览（管理端只读）：任务签名 → 沉淀 App、样本量、进化次数与调用质量。
import type { BaseResponse } from '@/shared/models/base'
import { get } from '@/shared/utils/request'

export interface AgentEvolutionItem {
  signature: string
  category: string
  app_id: string
  app_name: string
  status: string
  managed: boolean
  sample_count: number
  evolution_count: number
  last_evolved_at: string | null
  last_error: string
  episodes: number
  used_episodes: number
  resolved: number
  failed: number
}

export interface AgentEvolutionOverview {
  items: AgentEvolutionItem[]
  totals: { managed: number; published: number }
}

export const getAgentEvolutionOverview = (limit = 20) =>
  get<BaseResponse<AgentEvolutionOverview>>('/admin/agent-evolution', {
    params: { limit },
  })
