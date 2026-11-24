import type { OpenAPIDocument, OpenAPIOperation } from '@/admin/services/openapi-contract'

const METHOD_ORDER = ['get', 'post', 'put', 'patch', 'delete'] as const

export interface ContractRow {
  key: string
  method: string
  path: string
  module: string
  auth: string
  permission: string
  permissionSource: string
  summary: string
  sse: boolean
  paramsIncomplete: boolean
  responseIncomplete: boolean
  operation: OpenAPIOperation
}

export interface ContractFilters {
  keyword?: string
  module?: string
  auth?: string
}

export interface ContractStats {
  routes: number
  paths: number
  schemas: number
  sse: number
}

function moduleOf(operation: OpenAPIOperation): string {
  const tag = operation.tags?.[0]
  if (tag) return tag
  const source = operation['x-source'] || ''
  const base = source.split('/').pop() || ''
  return base.replace(/\.py$/, '') || 'other'
}

export function buildContractRows(spec: OpenAPIDocument | null): ContractRow[] {
  if (!spec?.paths) return []
  const rows: ContractRow[] = []
  for (const [path, operations] of Object.entries(spec.paths)) {
    for (const method of METHOD_ORDER) {
      const operation = operations[method]
      if (!operation) continue
      rows.push({
        key: `${method.toUpperCase()} ${path}`,
        method: method.toUpperCase(),
        path,
        module: moduleOf(operation),
        auth: operation['x-auth'] || 'public',
        permission: operation['x-permission'] || '',
        permissionSource: operation['x-permission-source'] || '',
        summary: operation.summary || operation.operationId || '',
        sse: Boolean(operation['x-sse']),
        paramsIncomplete: Boolean(operation['x-params-incomplete']),
        responseIncomplete: Boolean(operation['x-response-incomplete']),
        operation,
      })
    }
  }
  return rows.sort((left, right) => {
    const byPath = left.path.localeCompare(right.path)
    if (byPath !== 0) return byPath
    return METHOD_ORDER.indexOf(left.method.toLowerCase() as (typeof METHOD_ORDER)[number])
      - METHOD_ORDER.indexOf(right.method.toLowerCase() as (typeof METHOD_ORDER)[number])
  })
}

export function filterContractRows(rows: ContractRow[], filters: ContractFilters): ContractRow[] {
  const keyword = (filters.keyword || '').trim().toLowerCase()
  return rows.filter((row) => {
    if (filters.module && row.module !== filters.module) return false
    if (filters.auth && row.auth !== filters.auth) return false
    if (!keyword) return true
    return [row.path, row.summary, row.module, row.method]
      .some((field) => field.toLowerCase().includes(keyword))
  })
}

export function contractStats(spec: OpenAPIDocument | null): ContractStats {
  const rows = buildContractRows(spec)
  return {
    routes: rows.length,
    paths: Object.keys(spec?.paths || {}).length,
    schemas: Object.keys(spec?.components?.schemas || {}).length,
    sse: rows.filter((row) => row.sse).length,
  }
}

export function methodVariant(method: string): 'info' | 'success' | 'warning' | 'danger' | 'neutral' {
  switch (method.toUpperCase()) {
    case 'GET':
      return 'info'
    case 'POST':
      return 'success'
    case 'PUT':
    case 'PATCH':
      return 'warning'
    case 'DELETE':
      return 'danger'
    default:
      return 'neutral'
  }
}

export function authLabel(row: ContractRow): string {
  if (row.auth !== 'admin') return row.auth
  if (row.permission) return `admin(${row.permission})`
  if (row.permissionSource === 'global-rbac') return 'admin(rbac)'
  return 'admin'
}

/** 例：`path 1 · query 2 · body 3` */
export function paramSummary(operation: OpenAPIOperation): string {
  const params = operation.parameters || []
  if (!params.length) return ''
  const counts = new Map<string, number>()
  for (const param of params) {
    counts.set(param.in, (counts.get(param.in) || 0) + 1)
  }
  return [...counts.entries()]
    .map(([location, count]) => `${location} ${count}`)
    .join(' · ')
}
