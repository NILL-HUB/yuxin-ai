/**
 * 公共 AI 配置页的动态 i18n 键覆盖。
 *
 * 该页用 `t(\`admin.publicAIFeature.categories.${feature_category}\`)` 与
 * `modelTypes.${model_type}` 动态拼键，parity 测试只扫描字面量，抓不到这类缺失。
 * 本测试直接读后端内置功能清单，断言每个分类/模型类型在 zh-CN 与 en-US 都有文案，
 * 并断言分类筛选下拉覆盖后端出现的全部分类。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

import enUS from '@/shared/i18n/messages/en-US'
import zhCN from '@/shared/i18n/messages/zh-CN'

type UnknownRecord = Record<string, unknown>

const read = (relativePath: string) =>
  readFileSync(resolve(process.cwd(), relativePath), 'utf8')

const apiSource = read('../api/internal/service/public_ai_feature_service.py')
const viewSource = read('src/admin/views/PublicAIFeatureConfigView.vue')

const unique = (values: string[]) => [...new Set(values)]
const matches = (source: string, pattern: RegExp) =>
  [...source.matchAll(pattern)].map((match) => match[1])

const categories = unique(matches(apiSource, /"feature_category":\s*"([^"]+)"/g))
const modelTypes = unique(matches(apiSource, /"model_type":\s*"([^"]+)"/g))
const filterValues = unique(
  matches(
    viewSource,
    /\{\s*value:\s*'([^']*)',\s*label:\s*t\('admin\.publicAIFeature\.categories\./g,
  ),
)

const leaf = (obj: unknown, path: string): unknown =>
  path.split('.').reduce<unknown>((acc, segment) => {
    if (acc && typeof acc === 'object' && segment in (acc as UnknownRecord)) {
      return (acc as UnknownRecord)[segment]
    }
    return undefined
  }, obj)

describe('public AI feature i18n coverage', () => {
  it('scans a non-empty backend feature catalog', () => {
    expect(categories.length).toBeGreaterThan(0)
    expect(modelTypes.length).toBeGreaterThan(0)
  })

  it.each(categories)('category %s has zh/en label and filter option', (category) => {
    expect(leaf(zhCN, `admin.publicAIFeature.categories.${category}`)).toBeTruthy()
    expect(leaf(enUS, `admin.publicAIFeature.categories.${category}`)).toBeTruthy()
    expect(filterValues).toContain(category)
  })

  it.each(modelTypes)('model type %s has zh/en label', (type) => {
    expect(leaf(zhCN, `admin.publicAIFeature.modelTypes.${type}`)).toBeTruthy()
    expect(leaf(enUS, `admin.publicAIFeature.modelTypes.${type}`)).toBeTruthy()
  })
})
