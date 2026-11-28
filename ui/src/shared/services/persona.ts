import { del, get, patch, post } from '@/shared/utils/request'
import type { BaseResponse } from '@/shared/models/base'
import type {
  PersonaAdminCapability,
  PersonaCapabilityCatalogItem,
  PersonaChatResult,
  PersonaConfig,
  PersonaCreatePayload,
  PersonaDetail,
  PersonaRevenue,
  PersonaSkill,
  PersonaSummary,
  PersonaVersionSummary,
} from '@/shared/models/persona'

type ListResponse<T> = BaseResponse<{ list: T[] }>

// ---------------------------------------------------------------------------
// 用户端
// ---------------------------------------------------------------------------
export const listMyPersonas = () => get<ListResponse<PersonaSummary>>('/personas')

export const getPersonaConfig = () => get<BaseResponse<PersonaConfig>>('/personas/config')

export const listPersonaCapabilities = () =>
  get<ListResponse<PersonaCapabilityCatalogItem>>('/personas/capabilities')

export const listPersonaSkills = () => get<ListResponse<PersonaSkill>>('/personas/skills')

/** 可绑定的平台工作流（L2 多步编排）。 */
export const listPersonaWorkflows = () =>
  get<BaseResponse<{ list: Array<{ id: string; name: string; description: string; icon: string }> }>>(
    '/personas/workflows',
  )

/** 可绑定的 Skills（平台 + 自己的私有技能）。 */
export const listPersonaSkillPackages = () =>
  get<BaseResponse<{ list: Array<{ id: string; name: string; label: string; description: string }> }>>(
    '/personas/skill-packages',
  )

export const listPersonaMarket = (search = '', limit = 50) =>
  get<ListResponse<PersonaSummary>>('/personas/market', { params: { search, limit } })

export const createPersona = (payload: PersonaCreatePayload) =>
  post<BaseResponse<PersonaDetail>>('/personas', { body: payload })

export const guidePersona = (messages: Array<{ role: 'user' | 'assistant'; content: string }>) =>
  post<BaseResponse<PersonaDetail>>('/personas/guide', { body: { messages } })

export const getPersona = (persona_id: string) =>
  get<BaseResponse<PersonaDetail>>(`/personas/${persona_id}`)

export const updatePersona = (persona_id: string, payload: Partial<PersonaCreatePayload>) =>
  patch<BaseResponse<PersonaDetail>>(`/personas/${persona_id}`, { body: payload })

export const previewPersona = (persona_id: string, query: string) =>
  post<BaseResponse<PersonaChatResult>>(`/personas/${persona_id}/preview`, { body: { query } })

export const submitPersona = (persona_id: string) =>
  post<BaseResponse<{ submit: { status: string }; persona: PersonaDetail }>>(
    `/personas/${persona_id}/submit`,
  )

export const offlinePersona = (persona_id: string) =>
  post<BaseResponse<PersonaDetail>>(`/personas/${persona_id}/offline`)

export const chatWithPersona = (persona_id: string, query: string) =>
  post<BaseResponse<PersonaChatResult>>(`/personas/${persona_id}/chat`, { body: { query } })

export const ratePersona = (persona_id: string, call_id: string, rating: number) =>
  post<BaseResponse<{ call_id: string; rating: number }>>(`/personas/${persona_id}/rating`, {
    body: { call_id, rating },
  })

export const getPersonaRevenue = (persona_id: string) =>
  get<BaseResponse<PersonaRevenue>>(`/personas/${persona_id}/revenue`)

export const listPersonaVersions = (persona_id: string) =>
  get<BaseResponse<{ list: PersonaVersionSummary[] }>>(`/personas/${persona_id}/versions`)

export const rollbackPersona = (persona_id: string, version: number) =>
  post<BaseResponse<PersonaDetail>>(`/personas/${persona_id}/rollback`, { body: { version } })

// ---------------------------------------------------------------------------
// 管理端
// ---------------------------------------------------------------------------
export const listAdminPersonas = (search = '', status = 'all') =>
  get<ListResponse<PersonaSummary>>('/admin/personas', { params: { search, status } })

export const getAdminPersona = (persona_id: string) =>
  get<BaseResponse<PersonaDetail>>(`/admin/personas/${persona_id}`)

export const reviewAdminPersona = (persona_id: string, decision: 'approve' | 'reject', note = '') =>
  post<BaseResponse<PersonaDetail>>(`/admin/personas/${persona_id}/review`, {
    body: { decision, note },
  })

export const offlineAdminPersona = (persona_id: string, note = '') =>
  post<BaseResponse<PersonaDetail>>(`/admin/personas/${persona_id}/offline`, { body: { note } })

export const getAdminPersonaConfig = () =>
  get<BaseResponse<PersonaConfig>>('/admin/personas/config')

export const updateAdminPersonaConfig = (payload: Partial<PersonaConfig>) =>
  patch<BaseResponse<PersonaConfig>>('/admin/personas/config', { body: payload })

export const listAdminPersonaCapabilities = () =>
  get<ListResponse<PersonaAdminCapability>>('/admin/persona-capabilities')

export const createAdminPersonaCapability = (payload: Partial<PersonaAdminCapability>) =>
  post<BaseResponse<PersonaAdminCapability>>('/admin/persona-capabilities', { body: payload })

export const updateAdminPersonaCapability = (
  key: string,
  payload: Partial<PersonaAdminCapability>,
) =>
  patch<BaseResponse<PersonaAdminCapability>>(`/admin/persona-capabilities/${key}`, {
    body: payload,
  })

export const deleteAdminPersonaCapability = (key: string) =>
  del<BaseResponse<{ deleted: string }>>(`/admin/persona-capabilities/${key}`)
