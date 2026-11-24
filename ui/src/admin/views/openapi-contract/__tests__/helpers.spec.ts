import { describe, expect, it } from 'vitest'
import type { OpenAPIDocument } from '@/admin/services/openapi-contract'
import {
  authLabel,
  buildContractRows,
  contractStats,
  filterContractRows,
  methodVariant,
  paramSummary,
} from '@/admin/views/openapi-contract/helpers'

const spec: OpenAPIDocument = {
  openapi: '3.0.3',
  paths: {
    '/apps': {
      get: {
        tags: ['apps_routes'],
        operationId: 'list_apps',
        summary: '应用列表',
        'x-auth': 'user',
        parameters: [
          { name: 'page', in: 'query', schema: { type: 'integer' } },
          { name: 'account_id', in: 'query', schema: { type: 'string' } },
        ],
      },
      post: {
        tags: ['apps_routes'],
        operationId: 'create_app',
        summary: '创建应用',
        'x-auth': 'admin',
        'x-permission': 'app:create',
      },
    },
    '/health': {
      get: {
        tags: ['home_misc_routes'],
        operationId: 'health',
        summary: '健康检查',
        'x-auth': 'public',
        'x-sse': true,
      },
    },
  },
  components: { schemas: { AppResp: { type: 'object' } } },
}

describe('openapi contract helpers', () => {
  it('builds sorted rows with auth/permission metadata', () => {
    const rows = buildContractRows(spec)
    expect(rows.map((row) => row.key)).toEqual(['GET /apps', 'POST /apps', 'GET /health'])
    expect(rows[0].module).toBe('apps_routes')
    expect(rows[1].permission).toBe('app:create')
    expect(rows[2].sse).toBe(true)
  })

  it('filters by keyword/module/auth without mutating rows', () => {
    const rows = buildContractRows(spec)
    expect(filterContractRows(rows, { keyword: '创建' }).map((row) => row.key)).toEqual(['POST /apps'])
    expect(filterContractRows(rows, { module: 'home_misc_routes' }).map((row) => row.key)).toEqual(['GET /health'])
    expect(filterContractRows(rows, { auth: 'user' }).map((row) => row.key)).toEqual(['GET /apps'])
    expect(filterContractRows(rows, { keyword: 'missing' })).toHaveLength(0)
    expect(rows).toHaveLength(3)
  })

  it('computes stats from the document', () => {
    expect(contractStats(spec)).toEqual({ routes: 3, paths: 2, schemas: 1, sse: 1 })
  })

  it('maps method variants and auth labels', () => {
    const rows = buildContractRows(spec)
    expect(methodVariant('GET')).toBe('info')
    expect(methodVariant('POST')).toBe('success')
    expect(methodVariant('PATCH')).toBe('warning')
    expect(methodVariant('DELETE')).toBe('danger')
    expect(authLabel(rows[1])).toBe('admin(app:create)')
    expect(authLabel(rows[0])).toBe('user')
  })

  it('summarizes parameter locations', () => {
    const rows = buildContractRows(spec)
    expect(paramSummary(rows[0].operation)).toBe('query 2')
    expect(paramSummary(rows[2].operation)).toBe('')
  })
})
