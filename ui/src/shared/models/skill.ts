import type { BasePaginatorRequest, BasePaginatorResponse, BaseResponse } from '@/shared/models/base'

export type SkillCategory = {
  id: string
  name: string
  count: number
}

export type SkillToolInput = {
  name: string
  type: string
  required: boolean
  description: string
}

export type SkillTool = {
  name: string
  label: string
  description: string
  entrypoint: string
  inputs: SkillToolInput[]
}

export type SkillPackage = {
  id: string
  source_key: string
  source_path?: string
  name: string
  label: string
  icon: string
  description: string
  readme: string
  category: string
  tags: string[]
  capabilities: Record<string, unknown>
  executor_type: string
  tool_count: number
  tools: SkillTool[]
  task_keywords?: string[]
  enabled?: boolean
  current_version?: number
  sync_status?: string
  sync_error?: string
  skill_code?: string
  created_at: number
  updated_at: number
}

export type SkillBinding = SkillPackage & {
  skill_id: string
}

export type SkillBindingRequest = {
  skill_id: string
}

export type GetSkillsWithPageRequest = BasePaginatorRequest & {
  search_word?: string
  category?: string
}

export type GetSkillsCategoriesResponse = BaseResponse<{
  categories: SkillCategory[]
}>

export type GetSkillsWithPageResponse = BasePaginatorResponse<SkillPackage>

export type GetSkillResponse = BaseResponse<SkillPackage>
