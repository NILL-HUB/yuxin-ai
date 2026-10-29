/**
 * 系统提示词分类的动态 i18n 键覆盖。
 *
 * 页面用 `t(\`admin.systemKnowledge.prompt.categories.${category}\`)` 渲染分类，
 * parity 测试只扫描字面量。本测试读 `api/internal/core/prompts/index.yaml` 的
 * 真实分类，断言每个分类在 zh-CN / en-US 都有文案，且出现在分类筛选下拉中。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

import enUS from '@/shared/i18n/messages/en-US'
import zhCN from '@/shared/i18n/messages/zh-CN'

type UnknownRecord = Record<string, unknown>

const read = (relativePath: string) =>
  readFileSync(resolve(process.cwd(), relativePath), 'utf8')

const promptIndex = read('../api/internal/core/prompts/index.yaml')
const viewSource = read('src/admin/views/AdminSystemKnowledgeView.vue')

const unique = (values: string[]) => [...new Set(values)]
const matches = (source: string, pattern: RegExp) =>
  [...source.matchAll(pattern)].map((match) => match[1])

const categories = unique(
  matches(promptIndex, /^\s*category:\s*([a-z_]+)\s*$/gm),
)
const filterValues = unique(
  matches(
    viewSource,
    /\{\s*value:\s*'([^']*)',\s*label:\s*t\('admin\.systemKnowledge\.prompt\.categories\./g,
  ),
)

const leaf = (obj: unknown, path: string): unknown =>
  path.split('.').reduce<unknown>((acc, segment) => {
    if (acc && typeof acc === 'object' && segment in (acc as UnknownRecord)) {
      return (acc as UnknownRecord)[segment]
    }
    return undefined
  }, obj)

describe('system knowledge prompt category i18n coverage', () => {
  it('scans a non-empty prompt catalog', () => {
    expect(categories.length).toBeGreaterThan(0)
  })

  it.each(categories)('category %s has zh/en label and filter option', (category) => {
    expect(
      leaf(zhCN, `admin.systemKnowledge.prompt.categories.${category}`),
    ).toBeTruthy()
    expect(
      leaf(enUS, `admin.systemKnowledge.prompt.categories.${category}`),
    ).toBeTruthy()
    expect(filterValues).toContain(category)
  })
})
