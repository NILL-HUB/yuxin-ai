import { get } from '@/utils/request'
import type {
  GetMcpCategoriesResponse,
  GetMcpProviderResponse,
  GetMcpProvidersWithPageRequest,
  GetMcpProvidersWithPageResponse,
} from '@/models/mcp'

export const getMcpCategories = () => {
  return get<GetMcpCategoriesResponse>('/mcp-providers/categories')
}

const storePrefix = (admin: boolean) => (admin ? '/admin/store' : '')

export const getPublicMcpCategories = (admin = false) => {
  return get<GetMcpCategoriesResponse>(`${storePrefix(admin)}/mcp-providers/categories`)
}

export const getPublicMcpProvidersWithPage = (params: GetMcpProvidersWithPageRequest, admin = false) => {
  return get<GetMcpProvidersWithPageResponse>(`${storePrefix(admin)}/mcp-providers`, { params })
}

export const getPublicMcpProvider = (provider_key: string, admin = false) => {
  return get<GetMcpProviderResponse>(
    `${storePrefix(admin)}/mcp-providers/${encodeURIComponent(provider_key)}`,
  )
}

export const getMcpProvidersWithPage = (params: GetMcpProvidersWithPageRequest) => {
  return get<GetMcpProvidersWithPageResponse>('/mcp-providers', { params })
}

export const getMcpProvider = (provider_id: string) => {
  return get<GetMcpProviderResponse>(`/mcp-providers/${provider_id}`)
}

