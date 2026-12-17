<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import {
  createModel,
  createModelKey,
  createTierPolicy,
  deleteModel,
  deleteModelKey,
  deleteTierPolicy,
  listModelKeys,
  listModels,
  listTierPolicies,
  setModelKeyStatus,
  setModelStatus,
  updateModel,
  updateModelKey,
  updateTierPolicy,
} from '@/admin/services/admin-model-pool'
import { listProviderOptions } from '@/admin/services/admin-model-providers'
import { suggestSellPrices } from '@/admin/services/admin-pricing-suggest'
import { getErrorMessage } from '@/shared/utils/error'
import { perKToPerM, perMToPerK } from '@/admin/utils/pricing-unit'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppButton from '@/shared/components/AppButton.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'

type ModelRecord = {
  id: string
  provider: string
  model_name: string
  display_name: string
  description?: string
  tier: string
  capabilities: string[]
  price_per_1k_tokens: string
  input_price_per_1k_tokens?: string
  output_price_per_1k_tokens?: string
  input_cost_per_1k_tokens?: string
  output_cost_per_1k_tokens?: string
  max_input_tokens: number
  max_output_tokens: number
  status: string
  fallback_model_id?: string
  priority?: number
  model_type?: string
  compatible_api?: string
  embedding_dimension?: number
  price_per_call?: string
  cost_per_call?: string
  pricing_mode?: string
  peak_price_per_call?: string
  peak_cost_per_call?: string
  valley_price_per_call?: string
  valley_cost_per_call?: string
  peak_valley_enabled?: boolean
  cache_pricing_enabled?: boolean
  peak_windows?: string
  input_cached_price_per_1k_tokens?: string
  input_cached_cost_per_1k_tokens?: string
  peak_input_price_per_1k_tokens?: string
  peak_input_cost_per_1k_tokens?: string
  peak_output_price_per_1k_tokens?: string
  peak_output_cost_per_1k_tokens?: string
  peak_input_cached_price_per_1k_tokens?: string
  peak_input_cached_cost_per_1k_tokens?: string
  valley_input_price_per_1k_tokens?: string
  valley_input_cost_per_1k_tokens?: string
  valley_output_price_per_1k_tokens?: string
  valley_output_cost_per_1k_tokens?: string
  valley_input_cached_price_per_1k_tokens?: string
  valley_input_cached_cost_per_1k_tokens?: string
  created_at?: number
  updated_at?: number
  [key: string]: unknown
}

type ModelKeyRecord = {
  id: string
  provider: string
  key_alias: string
  key_mask: string
  // 后端权威字段：chat/embedding/web_search/api_tool...
  model_id?: string
  resource_kind?: string
  has_credentials?: boolean
  credential_fields?: string[]
  tenant_quota: string
  status: string
  failure_count: number
  effective_at?: number
  expires_at?: number
  created_at?: number
  updated_at?: number
}

type TierPolicy = {
  id: string
  tier_code: string
  tier_name: string
  sort_order: number
  allowed_models: string[]
  default_model: string
  routing_rules: Record<string, unknown>
  created_at?: number
  updated_at?: number
}

const { t } = useI18n()

// 注意：不含 web_search——搜索端点已迁入 API 工具域（2026-12-10），
// 它不再是可选模型类型，其计价资源行只在「API 工具」页改价。
const ALL_MODEL_TYPES = [
  'chat', 'embedding', 'multimodal',
  'image_generation', 'video_generation', 'ocr', 'tts', 'asr', 'rerank',
  'visual_embedding', 'api_tool',
]
// 模型配置页只展示模型类资源；api_tool 在独立 Tab 管理。
// web_search 自 2026-12-10 起也不再作为「模型类型」出现在本页：搜索端点已迁入
// API 工具域（端点/凭证/计费都在「API 工具」页），本页仅保留其计价资源行。
const MODEL_ONLY_TYPES = ALL_MODEL_TYPES.filter((type) => type !== 'api_tool')
const COMPATIBLE_APIS = ['openai', 'claude']
// 无上下文概念的模型类型：不展示也不校验 token 上限
const CONTEXT_LESS_MODEL_TYPES = [
  'image_generation', 'video_generation', 'tts', 'asr', 'ocr', 'visual_embedding',
  'api_tool',
]
// 上下文长度预设值，点击即填入；同时支持手动输入自定义值
const MAX_TOKENS_PRESETS = [
  { value: 4096, label: '4K' },
  { value: 8192, label: '8K' },
  { value: 16384, label: '16K' },
  { value: 32768, label: '32K' },
  { value: 65536, label: '64K' },
  { value: 131072, label: '128K' },
  { value: 200000, label: '200K' },
  { value: 393216, label: '384K' },
  { value: 524288, label: '512K' },
  { value: 1048576, label: '1M' },
  { value: 1572864, label: '1.5M' },
  { value: 2000000, label: '2M' },
]
// 最大输出长度预设值（支持长输出模型，最大 1M）
const OUTPUT_TOKENS_PRESETS = [
  { value: 512, label: '512' },
  { value: 1024, label: '1K' },
  { value: 2048, label: '2K' },
  { value: 4096, label: '4K' },
  { value: 8192, label: '8K' },
  { value: 16384, label: '16K' },
  { value: 32768, label: '32K' },
  { value: 65536, label: '64K' },
  { value: 131072, label: '128K' },
  { value: 200000, label: '200K' },
  { value: 262144, label: '256K' },
  { value: 393216, label: '384K' },
  { value: 524288, label: '512K' },
  { value: 1048576, label: '1M' },
]
// embedding 模型维度由后端自动探测（调用 API 探测实际维度），前端无需配置

type ProviderOption = {
  id: string
  name: string
  label: string
  description?: string
  default_base_url: string
  supported_model_types: string[]
}
const providerOptions = ref<ProviderOption[]>([])

const loading = ref(false)
const actionLoading = ref(false)
const activeTab = ref('models')


const models = ref<ModelRecord[]>([])
const keys = ref<ModelKeyRecord[]>([])
// Key 池按资源类型筛选：''=全部 / model / search / api_tool
const tiers = ref<TierPolicy[]>([])

type PoolPaginator = {
  total_record: number
  total_page: number
  current_page: number
  page_size: number
}

/** 模型/密钥两表各自的分页状态（此前固定第 1 页，超出 page_size 的记录不可见）。 */
const modelPaginator = ref<PoolPaginator>({ total_record: 0, total_page: 0, current_page: 1, page_size: 50 })
const keyPaginator = ref<PoolPaginator>({ total_record: 0, total_page: 0, current_page: 1, page_size: 50 })

// 模型列表档位筛选：空字符串表示"全部档位"
const filterTier = ref('')
// 资源类型筛选：chat / web_search / api_tool ...；空字符串表示全部
const filterModelType = ref('')

const getTierLabel = (tierCode: string) => {
  const tier = tiers.value.find((t) => t.tier_code === tierCode)
  return tier ? `${tier.tier_code} - ${tier.tier_name}` : tierCode
}

// 非模型类资源：不在「模型配置」页展示（2026-12-10 资源域拆分）。
// - api_tool：工具资源，端点/凭证/价格在「API 工具」页；
// - web_search：搜索端点已迁入 API 工具域，其资源行仅作按次计价（价格在工具页编辑）。
// 列表与所有模型下拉共用（避免把工具资源混进模型选择器）。
const NON_MODEL_RESOURCE_TYPES = new Set(['api_tool', 'web_search'])
const isModelResource = (item: { model_type?: string }) =>
  !NON_MODEL_RESOURCE_TYPES.has(item.model_type || 'chat')
const modelOnlyList = computed(() => models.value.filter(isModelResource))

const stats = computed(() => {
  const modelOnly = models.value.filter(isModelResource)
  return {
    modelTotal: modelOnly.length,
    modelEnabled: modelOnly.filter((item) => item.status === 'active').length,
    keyTotal: keys.value.length,
    tierTotal: tiers.value.length,
  }
})

const keySourceName = (key: ModelKeyRecord) => String(key.provider || '')

const modelModalVisible = ref(false)
const modelEditMode = ref(false)
const editingModelId = ref('')
const modelForm = ref({
  provider: '',
  model_name: '',
  display_name: '',
  description: '',
  tier: '2',
  capabilities: [] as string[],
  // 价格字段统一为 number：供 a-input-number 双向绑定，后端字符串在 openEditModel 回填时经 Number() 归一
  price_per_1k_tokens: 0,
  input_price_per_1k_tokens: 0,
  output_price_per_1k_tokens: 0,
  input_cost_per_1k_tokens: 0,
  output_cost_per_1k_tokens: 0,
  peak_valley_enabled: false,
  cache_pricing_enabled: false,
  peak_windows: '[]',
  input_cached_price_per_1k_tokens: 0,
  input_cached_cost_per_1k_tokens: 0,
  peak_input_price_per_1k_tokens: 0,
  peak_input_cost_per_1k_tokens: 0,
  peak_output_price_per_1k_tokens: 0,
  peak_output_cost_per_1k_tokens: 0,
  peak_input_cached_price_per_1k_tokens: 0,
  peak_input_cached_cost_per_1k_tokens: 0,
  valley_input_price_per_1k_tokens: 0,
  valley_input_cost_per_1k_tokens: 0,
  valley_output_price_per_1k_tokens: 0,
  valley_output_cost_per_1k_tokens: 0,
  valley_input_cached_price_per_1k_tokens: 0,
  valley_input_cached_cost_per_1k_tokens: 0,
  max_input_tokens: 0,
  max_output_tokens: 0,
  fallback_model_id: '',
  priority: 0,
  // 按次计价（元/次）：与 token 价格正交的独立形态（模态模型/搜索类模型用）。
  // 不参与 PRICING_FIELD_KEYS 的 /M→/1k 换算，原值提交。
  price_per_call: 0,
  cost_per_call: 0,
  pricing_mode: 'token',
  billing_unit: 'call',
  quantity_tiers: [] as Array<{ max: number; price: number; cost: number; label: string }>,
  peak_price_per_call: 0,
  peak_cost_per_call: 0,
  valley_price_per_call: 0,
  valley_cost_per_call: 0,
  model_type: 'chat',
  compatible_api: 'openai',
  embedding_dimension: 0,
})

const selectedProvider = computed(() =>
  providerOptions.value.find((p) => p.name === modelForm.value.provider),
)
const selectedProviderBaseUrl = computed(() => selectedProvider.value?.default_base_url || '')
const filteredModelTypeOptions = computed(() => {
  const supported = selectedProvider.value?.supported_model_types
  return supported && supported.length > 0 ? supported : ALL_MODEL_TYPES
})

// 表单字段口径为 /M tokens（显示层），售价与成本同为「元/M」，毛利预览无需任何汇率折算
type PricingInputDim = 'input' | 'output'
// 读取表单某维度的"当前档"售价/成本（/M 口径）：启用峰谷时取峰档（保守毛利），否则取 flat
const formPricingDimOf = (form: typeof modelForm.value, kind: 'price' | 'cost', dim: PricingInputDim): number => {
  const suffix = kind === 'price' ? 'price' : 'cost'
  if (form.peak_valley_enabled) {
    const peak = Number((form as unknown as Record<string, string>)[`peak_${dim}_${suffix}_per_1k_tokens`] || 0)
    const valley = Number((form as unknown as Record<string, string>)[`valley_${dim}_${suffix}_per_1k_tokens`] || 0)
    return peak > 0 ? peak : valley
  }
  return Number((form as unknown as Record<string, string>)[`${dim}_${suffix}_per_1k_tokens`] || 0)
}
const MARGIN_RATIO = 3
const formCallPricingOf = (form: typeof modelForm.value) => {
  const flatSell = Number(form.price_per_call || 0)
  const flatCost = Number(form.cost_per_call || 0)
  if (!form.peak_valley_enabled) return { sell: flatSell, cost: flatCost }
  return {
    sell: Number(form.peak_price_per_call || 0) || Number(form.valley_price_per_call || 0) || flatSell,
    cost: Number(form.peak_cost_per_call || 0) || Number(form.valley_cost_per_call || 0) || flatCost,
  }
}
// 毛利预览：常规按 3:1 token 用量；单次按一次调用售价-成本
const marginPreview = computed(() => {
  const f = modelForm.value
  if (f.pricing_mode === 'per_call') {
    const { sell, cost } = formCallPricingOf(f)
    return sell > 0 ? sell - cost : null
  }
  const sellIn = formPricingDimOf(f, 'price', 'input')
  const sellOut = formPricingDimOf(f, 'price', 'output')
  const costIn = formPricingDimOf(f, 'cost', 'input')
  const costOut = formPricingDimOf(f, 'cost', 'output')
  if (!sellIn && !sellOut) return null
  const sell = sellIn * MARGIN_RATIO + sellOut
  const cost = costIn * MARGIN_RATIO + costOut
  return sell - cost
})
const marginPercent = computed(() => {
  const f = modelForm.value
  if (f.pricing_mode === 'per_call') {
    const { sell, cost } = formCallPricingOf(f)
    return sell > 0 ? ((sell - cost) / sell) * 100 : 0
  }
  const sellIn = formPricingDimOf(f, 'price', 'input')
  const sellOut = formPricingDimOf(f, 'price', 'output')
  const sell = sellIn * MARGIN_RATIO + sellOut
  if (sell <= 0) return 0
  const margin = marginPreview.value || 0
  return (margin / sell) * 100
})
const formatSigned = (value: number) => {
  const n = Math.round(Number(value) || 0)
  return n > 0 ? `+${n}` : `${n}`
}
// 拆分售价是否已配置：任一档任一维度 >0 即认为拆售价生效，兜底单价不参与计费
const splitSellPriceActive = computed(() => {
  const f = modelForm.value
  const candidates = [
    f.input_price_per_1k_tokens,
    f.output_price_per_1k_tokens,
    f.peak_input_price_per_1k_tokens,
    f.peak_output_price_per_1k_tokens,
    f.valley_input_price_per_1k_tokens,
    f.valley_output_price_per_1k_tokens,
  ]
  return candidates.some((v) => Number(v || 0) > 0)
})

// 读取模型某维度的"当前档"售价/成本：启用峰谷时取峰档（保守毛利），否则取 flat
const pricingDimOf = (record: ModelRecord, kind: 'price' | 'cost', dim: 'input' | 'output' | 'inputCached') => {
  const pv = toBool(record.peak_valley_enabled)
  const suffix = kind === 'price' ? 'price_per_1k_tokens' : 'cost_per_1k_tokens'
  if (pv) {
    const peak = Number((record as unknown as Record<string, string>)[`peak_${dim === 'inputCached' ? 'input_cached' : dim}_${suffix}`] || 0)
    const valley = Number((record as unknown as Record<string, string>)[`valley_${dim === 'inputCached' ? 'input_cached' : dim}_${suffix}`] || 0)
    return { peak, valley }
  }
  const flat = Number((record as unknown as Record<string, string>)[`${dim === 'inputCached' ? 'input_cached' : dim}_${suffix}`] || 0)
  return { peak: flat, valley: flat }
}

// 参考毛利率：取峰档售价/成本（保守口径），参考用量 3:1 权重；返回（利润 ÷ 售价 × 100）的百分数
const marginOf = (record: ModelRecord) => {
  if (pricingModeOf(record) === 'per_call') {
    const sellCall = toBool(record.peak_valley_enabled)
      ? (num(record.peak_price_per_call) || num(record.price_per_call))
      : num(record.price_per_call)
    const costCall = toBool(record.peak_valley_enabled)
      ? (num(record.peak_cost_per_call) || num(record.cost_per_call))
      : num(record.cost_per_call)
    if (sellCall <= 0) return costCall > 0 ? -100 : 0
    return ((sellCall - costCall) / sellCall) * 100
  }
  const { peak: costIn } = pricingDimOf(record, 'cost', 'input')
  const { peak: costOut } = pricingDimOf(record, 'cost', 'output')
  const { peak: sellIn } = pricingDimOf(record, 'price', 'input')
  const { peak: sellOut } = pricingDimOf(record, 'price', 'output')
  const fallback = num(record.price_per_1k_tokens)
  const sell = sellIn * 3 + sellOut || fallback
  const cost = costIn * 3 + costOut
  if (sell <= 0) return cost > 0 ? -100 : 0
  return ((sell - cost) / sell) * 100
}
// 谷峰/缓存拆分定价字段（提交时统一转为字符串）
const PRICING_FIELD_KEYS = [
  'input_cached_price_per_1k_tokens',
  'input_cached_cost_per_1k_tokens',
  'peak_input_price_per_1k_tokens',
  'peak_input_cost_per_1k_tokens',
  'peak_output_price_per_1k_tokens',
  'peak_output_cost_per_1k_tokens',
  'peak_input_cached_price_per_1k_tokens',
  'peak_input_cached_cost_per_1k_tokens',
  'valley_input_price_per_1k_tokens',
  'valley_input_cost_per_1k_tokens',
  'valley_output_price_per_1k_tokens',
  'valley_output_cost_per_1k_tokens',
  'valley_input_cached_price_per_1k_tokens',
  'valley_input_cached_cost_per_1k_tokens',
] as const
// 常规 flat 4 个价格字段（含兜底单价），与峰谷/缓存字段一同做 /M→/1k 换算后提交
const FLAT_PRICE_FIELD_KEYS = [
  'price_per_1k_tokens',
  'input_price_per_1k_tokens',
  'output_price_per_1k_tokens',
  'input_cost_per_1k_tokens',
  'output_cost_per_1k_tokens',
] as const

// 后端开关字段契约为 boolean；保留宽松解析兼容历史缓存/旧接口返回的字符串
const toBool = (value: unknown): boolean => {
  if (typeof value === 'boolean') return value
  return ['true', '1', 'yes', 'on'].includes(String(value ?? '').toLowerCase())
}
const stringifyPriceField = (value: unknown): string =>
  value === null || value === undefined || value === '' ? '0.000000' : String(value)

const pricingErrors = ref<string[]>([])

// 峰谷窗口编辑器行
type PeakWindowRow = {
  days: number[]
  start: string
  end: string
}
// 星期选项：0=周日 ~ 6=周六，value 与后端 days 字段的 0-6 序号一致
const WEEKDAY_OPTIONS = [
  { value: 0, label: '周日' },
  { value: 1, label: '周一' },
  { value: 2, label: '周二' },
  { value: 3, label: '周三' },
  { value: 4, label: '周四' },
  { value: 5, label: '周五' },
  { value: 6, label: '周六' },
]
const windowsParseError = ref(false)
const peakWindowsDirty = ref(false)

const parseDays = (days?: unknown): number[] => {
  if (typeof days === 'number') return [days]
  if (typeof days !== 'string' || !days.trim()) return []
  const daysStr = days.trim()
  if (/^\d(-\d)?$/.test(daysStr)) {
    const [from, to] = daysStr.split('-').map(Number)
    if (to === undefined) return [from]
    const out: number[] = []
    for (let i = from; i <= to; i += 1) out.push(i % 7)
    return out
  }
  return daysStr.split(',').map(Number).filter((n) => !Number.isNaN(n) && n >= 0 && n <= 6)
}

// modelForm.peak_windows 为 JSON 字符串，此处解析为编辑器行；解析失败回退空数组并提示
const peakWindowRows = computed<PeakWindowRow[]>({
  get() {
    const raw = modelForm.value.peak_windows
    if (typeof raw !== 'string' || !raw.trim()) return []
    try {
      const arr = JSON.parse(raw)
      if (!Array.isArray(arr)) return []
      return arr.map((item: Record<string, unknown>) => ({
        days: parseDays(item?.days),
        start: String(item?.start ?? ''),
        end: String(item?.end ?? ''),
      }))
    } catch {
      return []
    }
  },
  set(rows: PeakWindowRow[]) {
    modelForm.value.peak_windows = JSON.stringify(rows.map((row) => ({ days: row.days.join(','), start: row.start, end: row.end })))
  },
})
const setPeakWindows = (rows: PeakWindowRow[]) => {
  windowsParseError.value = false
  peakWindowRows.value = rows
  peakWindowsDirty.value = true
}
const updatePeakWindowRow = (index: number, patch: Partial<PeakWindowRow>) => {
  const rows = peakWindowRows.value.map((row, i) => (i === index ? { ...row, ...patch } : row))
  setPeakWindows(rows)
}
const onPeakWindowDaysChange = (index: number, value: unknown) => {
  updatePeakWindowRow(index, { days: Array.isArray(value) ? value.map(Number) : [] })
}
const onPeakWindowStartChange = (index: number, value: unknown) => {
  updatePeakWindowRow(index, { start: String(value ?? '') })
}
const onPeakWindowEndChange = (index: number, value: unknown) => {
  updatePeakWindowRow(index, { end: String(value ?? '') })
}
const addPeakWindow = () => {
  setPeakWindows([...peakWindowRows.value, { days: [1, 2, 3, 4, 5], start: '09:00', end: '12:00' }])
}
const removePeakWindow = (index: number) => {
  const rows = peakWindowRows.value.filter((_, i) => i !== index)
  setPeakWindows(rows)
}

// 仅当未配置任何窗口时才按供应商默认填充，绝不覆盖用户已配置的窗口
const applyProviderDefaultWindows = () => {
  if (peakWindowRows.value.length > 0) return
  const provider = String(modelForm.value.provider || '').toLowerCase()
  if (provider === 'siliconflow') {
    // 低谷 02:00-08:00 → 峰窗口为每日两段
    setPeakWindows([
      { days: [0, 1, 2, 3, 4, 5, 6], start: '00:00', end: '02:00' },
      { days: [0, 1, 2, 3, 4, 5, 6], start: '08:00', end: '24:00' },
    ])
  } else {
    setPeakWindows([
      { days: [0, 1, 2, 3, 4], start: '09:00', end: '12:00' },
      { days: [0, 1, 2, 3, 4], start: '14:00', end: '18:00' },
    ])
  }
}
const handlePeakValleyEnabled = () => {
  // 校验非法 JSON：一旦打开谷峰开关且表单里遗留非法 JSON，提示并按空处理
  const raw = modelForm.value.peak_windows
  if (typeof raw === 'string' && raw.trim()) {
    try {
      const parsed = JSON.parse(raw)
      if (!Array.isArray(parsed)) {
        windowsParseError.value = true
        peakWindowRows.value = []
        return
      }
    } catch {
      windowsParseError.value = true
      modelForm.value.peak_windows = '[]'
      peakWindowRows.value = []
      return
    }
  }
  if (peakWindowRows.value.length === 0) {
    applyProviderDefaultWindows()
  }
}
// 值变化时按需初始化窗口（幂等：仅在从常规切到峰谷的一次转变时触发，绝不覆盖已有窗口）
watch(() => modelForm.value.peak_valley_enabled, (enabled) => {
  if (enabled) {
    handlePeakValleyEnabled()
  }
})
const validatePeakWindows = (): boolean => {
  if (!modelForm.value.peak_valley_enabled) return true
  const rows = peakWindowRows.value
  if (rows.length === 0) return true
  const timeRe = /^([01]\d|2[0-3]):[0-5]\d$/
  const midNightRe = /^24:00$/
  const weekdays = new Set([0, 1, 2, 3, 4, 5, 6])
  for (let i = 0; i < rows.length; i += 1) {
    const row = rows[i]
    const rowWeekdays = Array.isArray(row.days) ? row.days : []
    if (rowWeekdays.length === 0) {
      Message.warning(t('admin.models.pricingMode.windowsRowError', { index: i + 1, reason: t('admin.models.pricingMode.windowsReasonDays') }))
      return false
    }
    if (rowWeekdays.some((d) => !weekdays.has(Number(d)))) {
      Message.warning(t('admin.models.pricingMode.windowsRowError', { index: i + 1, reason: t('admin.models.pricingMode.windowsReasonDays') }))
      return false
    }
    const endIsMidnight = midNightRe.test(row.end)
    const startValid = typeof row.start === 'string' && timeRe.test(row.start)
    const endValid = typeof row.end === 'string' && (endIsMidnight || timeRe.test(row.end))
    if (!startValid) {
      Message.warning(t('admin.models.pricingMode.windowsRowError', { index: i + 1, reason: t('admin.models.pricingMode.windowsReasonStart') }))
      return false
    }
    if (!endValid) {
      Message.warning(t('admin.models.pricingMode.windowsRowError', { index: i + 1, reason: t('admin.models.pricingMode.windowsReasonEnd') }))
      return false
    }
    if (!endIsMidnight && row.end <= row.start) {
      Message.warning(t('admin.models.pricingMode.windowsRowError', { index: i + 1, reason: t('admin.models.pricingMode.windowsReasonOrder') }))
      return false
    }
  }
  return true
}
const parsePeakWindowsWarnings = (): string[] => {
  const raw = modelForm.value.peak_windows
  if (typeof raw !== 'string' || !raw.trim()) return []
  try {
    const arr = JSON.parse(raw)
    if (!Array.isArray(arr)) return ['unparseable']
    const timeRe = /^([01]\d|2[0-3]):[0-5]\d$/
    return arr.some((item: Record<string, unknown>) => {
      const days = parseDays(item?.days)
      const start = String(item?.start ?? '')
      const end = String(item?.end ?? '')
      const startValid = timeRe.test(start)
      const endValid = /^24:00$/.test(end) || timeRe.test(end)
      return !startValid || !endValid || days.length === 0
    })
      ? ['invalid-row']
      : []
  } catch {
    return ['unparseable']
  }
}
const peakWindowsWarnings = computed<string[]>(() => {
  if (!modelForm.value.peak_valley_enabled) return []
  if (windowsParseError.value) return ['unparseable']
  if (peakWindowsDirty.value) return []
  return parsePeakWindowsWarnings()
})

// 自动定价建议预览
type SuggestRow = {
  key: string
  label: string
  current: string
  suggested: string
}
const priceKeyDefs: { key: string; item: string; dimension: string; cache: boolean }[] = [
  { key: 'peak_input_price_per_1k_tokens', item: 'peak', dimension: 'input', cache: false },
  { key: 'peak_output_price_per_1k_tokens', item: 'peak', dimension: 'output', cache: false },
  { key: 'peak_input_cached_price_per_1k_tokens', item: 'peak', dimension: 'input', cache: true },
  { key: 'valley_input_price_per_1k_tokens', item: 'valley', dimension: 'input', cache: false },
  { key: 'valley_output_price_per_1k_tokens', item: 'valley', dimension: 'output', cache: false },
  { key: 'valley_input_cached_price_per_1k_tokens', item: 'valley', dimension: 'input', cache: true },
  { key: 'input_cached_price_per_1k_tokens', item: 'regular', dimension: 'input', cache: true },
  { key: 'input_price_per_1k_tokens', item: 'regular', dimension: 'input', cache: false },
  { key: 'output_price_per_1k_tokens', item: 'regular', dimension: 'output', cache: false },
]
const peakTag = computed(() => t('admin.models.pricingMode.tag.peak'))
const valleyTag = computed(() => t('admin.models.pricingMode.tag.valley'))
const labelForPriceKey = (key: string): string => {
  const def = priceKeyDefs.find((d) => d.key === key)
  if (!def) return key
  const tag = def.item === 'peak' ? peakTag.value : def.item === 'valley' ? valleyTag.value : ''
  const dim = def.cache
    ? t('admin.models.pricingMode.dim.inputCached')
    : def.dimension === 'input'
      ? t('admin.models.pricingMode.dim.input')
      : t('admin.models.pricingMode.dim.output')
  return tag ? `${tag} · ${dim}` : dim
}
const formatSuggestPrice = (value: unknown): string => {
  const n = Number(value ?? '')
  if (value === null || value === undefined || value === '' || Number.isNaN(n)) return '—'
  return perKToPerM(n)
}
const currentPriceOf = (key: string): string => {
  const modelValue = (modelForm.value as Record<string, unknown>)[key]
  const n = Number(modelValue ?? '')
  return !Number.isNaN(n) && n > 0 ? String(n) : '—'
}
const suggestRows = ref<SuggestRow[]>([])
const suggestWarnings = ref<string[]>([])
const pricingPreviewVisible = ref(false)
const pricingPreviewLoading = ref(false)
const fallbackSuggestRecord = ref<Record<string, string>>({})

const buildSuggestPreview = (key: string, value: unknown) => {
  const def = priceKeyDefs.find((d) => d.key === key)
  if (!def) return
  suggestRows.value.push({
    key,
    label: labelForPriceKey(key),
    current: currentPriceOf(key),
    suggested: formatSuggestPrice(value),
  })
}
const openPricingSuggest = async () => {
  pricingPreviewLoading.value = true
  try {
    // 表单为 /M 口径，后端建议引擎按 /1k 计算：先换算回 /1k 提交
    const perKForm = { ...modelForm.value } as Record<string, unknown>
    ;[...PRICING_FIELD_KEYS, ...FLAT_PRICE_FIELD_KEYS].forEach((key) => {
      perKForm[key] = perMToPerK(perKForm[key])
    })
    const resp = await suggestSellPrices(
      {
        ...perKForm,
        peak_valley_enabled: Boolean(modelForm.value.peak_valley_enabled),
        cache_pricing_enabled: Boolean(modelForm.value.cache_pricing_enabled),
      },
      0.3,
    )
    if (resp) {
      suggestWarnings.value = Array.isArray(resp.warnings) ? resp.warnings.map((w) => String(w)) : []
      // 新结构优先取 resp.suggestions；为空则回退到顶层展开的旧结构
      const inner = resp.suggestions && typeof resp.suggestions === 'object' && !Array.isArray(resp.suggestions)
        ? (resp.suggestions as Record<string, unknown>)
        : {}
      const source = Object.keys(inner).length > 0
        ? inner
        : Object.fromEntries(Object.entries(resp).filter(([key]) => key !== 'suggestions' && key !== 'applied' && key !== 'warnings'))
      // 后端建议为 /1k 口径：预览按 /M 展示，应用时以 /M 写入表单
      fallbackSuggestRecord.value = Object.fromEntries(
        Object.keys(source)
          .filter((key) => (key in modelForm.value))
          .map((key) => [key, perKToPerM(source[key])]),
      )
      suggestRows.value = []
      Object.entries(source).forEach(([key, value]) => buildSuggestPreview(key, value))
      pricingPreviewVisible.value = true
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.getPricingSuggestFailed')))
  } finally {
    pricingPreviewLoading.value = false
  }
}
const cancelPricingSuggest = () => {
  pricingPreviewVisible.value = false
  suggestRows.value = []
  suggestWarnings.value = []
}
const applyPricingSuggest = () => {
  const formRecord = modelForm.value as Record<string, unknown>
  Object.entries(fallbackSuggestRecord.value).forEach(([key, value]) => {
    if (key in formRecord) {
      // 建议值为 /M 数字字符串，写入前转为 number 以兼容 a-input-number
      formRecord[key] = Number(value) || 0
    }
  })
  pricingPreviewVisible.value = false
  Message.success(t('admin.models.messages.pricingSuggestApplied'))
}
// 列表「定价」列展示结构：峰谷 / 普通两态，均含售价+成本，缓存单独行（/M 口径）
type PricingLine = { label: string; sell: string; cost: string; tone: 'peak' | 'valley' | 'flat' }
const num = (v?: string): number => Number(v || 0)
const fmtM = (v?: string): string => perKToPerM(v)
// 按量单价展示：单位必须跟随 billing_unit（2026-12-02 修复）。
//
// 历史缺陷：这里硬编码 `/次`，于是把模型设成「1 元/分钟」保存后，
// 列表页仍显示「1.000000/次」——单位与应用口径对不上，用户看到的价格标签是错的
// （后端计价其实是按 minute 正确计算的，只是展示层写死）。
const unitLabelOf = (unit?: string): string => {
  const key = String(unit || 'call').trim() || 'call'
  // i18n 未覆盖的单位原样显示，避免出现裸键
  const known = ['call', 'second', 'minute', 'image', 'video']
  return known.includes(key) ? t(`admin.models.pricing.units.${key}`) : key
}
const fmtCall = (v?: string, unit?: string): string =>
  `${Number(v || 0).toFixed(6)}/${unitLabelOf(unit)}`
const pricingModeOf = (model: ModelRecord): 'token' | 'per_call' =>
  String(model.pricing_mode || 'token') === 'per_call'
    ? 'per_call'
    : 'token'
const handlePricingModeChange = () => {
  if (modelForm.value.pricing_mode === 'per_call') {
    modelForm.value.cache_pricing_enabled = false
  }
}
const pricingBlockOf = (model: ModelRecord): { lines: PricingLine[]; cached: { sell: string; cost: string } | null } => {
  const lines: PricingLine[] = []
  let cached: { sell: string; cost: string } | null = null
  // 单次计价：元/次，峰谷开启时按峰/谷档展示；未配置档位回退常规价
  if (pricingModeOf(model) === 'per_call') {
    const flatSell = num(model.price_per_call)
    const flatCost = num(model.cost_per_call)
    if (toBool(model.peak_valley_enabled)) {
      const peakSell = num(model.peak_price_per_call) || flatSell
      const peakCost = num(model.peak_cost_per_call) || flatCost
      const valleySell = num(model.valley_price_per_call) || flatSell
      const valleyCost = num(model.valley_cost_per_call) || flatCost
      if (peakSell > 0 || peakCost > 0) {
        lines.push({ label: '峰', sell: fmtCall(String(peakSell), model.billing_unit), cost: fmtCall(String(peakCost), model.billing_unit), tone: 'peak' })
      }
      if (valleySell > 0 || valleyCost > 0) {
        lines.push({ label: '谷', sell: fmtCall(String(valleySell), model.billing_unit), cost: fmtCall(String(valleyCost), model.billing_unit), tone: 'valley' })
      }
      return { lines, cached: null }
    }
    if (flatSell > 0 || flatCost > 0) {
      lines.push({ label: '常规', sell: fmtCall(String(flatSell), model.billing_unit), cost: fmtCall(String(flatCost), model.billing_unit), tone: 'flat' })
    }
    return { lines, cached: null }
  }
  const cacheOn = toBool(model.cache_pricing_enabled)
  if (toBool(model.peak_valley_enabled)) {
    const peakSell = fmtM(model.peak_input_price_per_1k_tokens) + '/' + fmtM(model.peak_output_price_per_1k_tokens)
    const peakCost = fmtM(model.peak_input_cost_per_1k_tokens) + '/' + fmtM(model.peak_output_cost_per_1k_tokens)
    const valleySell = fmtM(model.valley_input_price_per_1k_tokens) + '/' + fmtM(model.valley_output_price_per_1k_tokens)
    const valleyCost = fmtM(model.valley_input_cost_per_1k_tokens) + '/' + fmtM(model.valley_output_cost_per_1k_tokens)
    if (peakSell !== '0/0' || peakCost !== '0/0') lines.push({ label: '峰', sell: peakSell, cost: peakCost, tone: 'peak' })
    if (valleySell !== '0/0' || valleyCost !== '0/0') lines.push({ label: '谷', sell: valleySell, cost: valleyCost, tone: 'valley' })
    if (cacheOn) {
      cached = {
        sell: fmtM(model.peak_input_cached_price_per_1k_tokens) + '/' + fmtM(model.valley_input_cached_price_per_1k_tokens),
        cost: fmtM(model.peak_input_cached_cost_per_1k_tokens) + '/' + fmtM(model.valley_input_cached_cost_per_1k_tokens),
      }
    }
    return { lines, cached }
  }
  // 普通模式
  const sell = fmtM(model.input_price_per_1k_tokens) + '/' + fmtM(model.output_price_per_1k_tokens)
  const cost = fmtM(model.input_cost_per_1k_tokens) + '/' + fmtM(model.output_cost_per_1k_tokens)
  if (num(model.input_price_per_1k_tokens) || num(model.output_price_per_1k_tokens) || num(model.input_cost_per_1k_tokens) || num(model.output_cost_per_1k_tokens)) {
    lines.push({ label: '常规', sell, cost, tone: 'flat' })
  }
  if (cacheOn) {
    cached = { sell: fmtM(model.input_cached_price_per_1k_tokens), cost: fmtM(model.input_cached_cost_per_1k_tokens) }
  }
  return { lines, cached }
}
// 列表毛利标签：售价与成本同为元/1k，同单位直减后折算为 /M（marginOf 返回元/M）
// 当前模型类型是否需要上下文长度配置
const hasContextField = computed(() => !CONTEXT_LESS_MODEL_TYPES.includes(modelForm.value.model_type))
/**
 * 按模型类型推断默认计量单位（与后端 `_default_billing_unit` 同源口径）。
 *
 * 为什么前端也要有：新建表单默认 `billing_unit='call'` 会**覆盖**后端默认值，
 * 于是「图像生成模型默认按次、语音默认按次」——保存后价格标签与真实计价口径
 * 不一致（用户设 2 元/分钟，页面显示 2 元/次）。切换类型时自动带上正确单位。
 */
const DEFAULT_BILLING_UNIT_BY_TYPE: Record<string, string> = {
  image_generation: 'image',
  video_generation: 'second',
  tts: 'second',
  asr: 'second',
  ocr: 'image',
  digital_human: 'second',
}
const defaultUnitForType = (modelType?: string): string =>
  DEFAULT_BILLING_UNIT_BY_TYPE[String(modelType || '')] || 'call'
// 切换模型类型时，自动调整 token 上限：切到无上下文类型时清零，切到有上下文类型且当前为 0 时恢复默认
watch(
  () => modelForm.value.model_type,
  (newType, oldType) => {
    if (newType === oldType) return
    if (CONTEXT_LESS_MODEL_TYPES.includes(newType)) {
      modelForm.value.max_input_tokens = 0
      modelForm.value.max_output_tokens = 0
    } else if (CONTEXT_LESS_MODEL_TYPES.includes(oldType) && modelForm.value.max_input_tokens === 0) {
      modelForm.value.max_input_tokens = 131072
      if (modelForm.value.max_output_tokens === 0) {
        modelForm.value.max_output_tokens = 4096
      }
    }
    // 计量单位跟随类型：仅在用户没手动改过（仍是上一类型默认值）时自动切，
    // 避免把用户显式选过的「分钟」覆盖成「秒」。
    if (modelForm.value.billing_unit === defaultUnitForType(oldType)) {
      modelForm.value.billing_unit = defaultUnitForType(newType)
    }
  },
)

const keyModalVisible = ref(false)
const keyForm = ref({
  provider: 'openai',
  key_alias: '',
  key_value: '',
  tenant_quota: '0.0000',
  model_id: '',
  effective_at: '',
  expires_at: '',
})
const keyDateRange = ref<number[]>([])
const keyEditMode = ref(false)
const editingKeyId = ref('')

const tierModalVisible = ref(false)
const tierEditMode = ref(false)
const editingTierCode = ref('')
const tierForm = ref({
  tier_code: '',
  tier_name: '',
  sort_order: 0,
  allowed_models: [] as string[],
  default_model: '',
})

const loadAll = async () => {
  loading.value = true
  try {
    const [modelResult, keyResult, tierResult, optionsResult] = await Promise.all([
      listModels({
        exclude_model_type: 'api_tool',
        model_type: filterModelType.value || undefined,
        tier: filterTier.value || undefined,
        current_page: modelPaginator.value.current_page,
        page_size: modelPaginator.value.page_size,
      }),
      listModelKeys({
        exclude_resource_kind: 'api_tool',
        current_page: keyPaginator.value.current_page,
        page_size: keyPaginator.value.page_size,
      }),
      listTierPolicies(),
      listProviderOptions(),
    ]) as [
      { data?: { list?: ModelRecord[]; paginator?: PoolPaginator } },
      { data?: { list?: ModelKeyRecord[]; paginator?: PoolPaginator } },
      { data?: { list?: TierPolicy[] } },
      { data?: { options?: ProviderOption[] } },
    ]
    models.value = modelResult.data?.list || []
    if (modelResult.data?.paginator) modelPaginator.value = modelResult.data.paginator
    keys.value = keyResult.data?.list || []
    if (keyResult.data?.paginator) keyPaginator.value = keyResult.data.paginator
    tiers.value = tierResult.data?.list || []
    providerOptions.value = optionsResult.data?.options || []
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.loadFailed')))
  } finally {
    loading.value = false
  }
}
watch([filterModelType, filterTier], () => {
  modelPaginator.value.current_page = 1
  loadAll()
})

const { page: modelPage, pageSize: modelPageSize } = paginationFromState(modelPaginator)
const modelTotal = computed(() => modelPaginator.value.total_record)
const { onPageChange: onModelPageChange, onPageSizeChange: onModelPageSizeChange } = usePagination({
  page: modelPage,
  pageSize: modelPageSize,
  total: modelTotal,
  reload: loadAll,
})
const { page: keyPage, pageSize: keyPageSize } = paginationFromState(keyPaginator)
const keyTotal = computed(() => keyPaginator.value.total_record)
const { onPageChange: onKeyPageChange, onPageSizeChange: onKeyPageSizeChange } = usePagination({
  page: keyPage,
  pageSize: keyPageSize,
  total: keyTotal,
  reload: loadAll,
})

/**
 * 模型表翻页 / 调整每页条数。
 */
/**
 * 密钥表翻页 / 调整每页条数。
 */
const openCreateModel = () => {
  modelEditMode.value = false
  editingModelId.value = ''
  pricingErrors.value = []
  modelForm.value = {
    provider: providerOptions.value[0]?.name || '',
    model_name: '',
    display_name: '',
    description: '',
    // 默认选第一个档位（已创建的档位才可选），无档位时为空
    tier: tiers.value[0]?.tier_code || '',
    capabilities: [],
    price_per_1k_tokens: 0,
    input_price_per_1k_tokens: 0,
    output_price_per_1k_tokens: 0,
    input_cost_per_1k_tokens: 0,
    output_cost_per_1k_tokens: 0,
    peak_valley_enabled: false,
    cache_pricing_enabled: false,
    peak_windows: '[]',
    input_cached_price_per_1k_tokens: 0,
    input_cached_cost_per_1k_tokens: 0,
    peak_input_price_per_1k_tokens: 0,
    peak_input_cost_per_1k_tokens: 0,
    peak_output_price_per_1k_tokens: 0,
    peak_output_cost_per_1k_tokens: 0,
    peak_input_cached_price_per_1k_tokens: 0,
    peak_input_cached_cost_per_1k_tokens: 0,
    valley_input_price_per_1k_tokens: 0,
    valley_input_cost_per_1k_tokens: 0,
    valley_output_price_per_1k_tokens: 0,
    valley_output_cost_per_1k_tokens: 0,
    valley_input_cached_price_per_1k_tokens: 0,
    valley_input_cached_cost_per_1k_tokens: 0,
    max_input_tokens: 131072,
    max_output_tokens: 4096,
    fallback_model_id: '',
    priority: 0,
    price_per_call: 0,
    cost_per_call: 0,
    pricing_mode: 'token',
    // 跟随默认模型类型（chat → call）；切类型时 watch 会自动同步
    billing_unit: defaultUnitForType('chat'),
  quantity_tiers: [] as Array<{ max: number; price: number; cost: number; label: string }>,
    peak_price_per_call: 0,
    peak_cost_per_call: 0,
    valley_price_per_call: 0,
    valley_cost_per_call: 0,
    model_type: 'chat',
    compatible_api: 'openai',
    embedding_dimension: 0,
  }
  modelModalVisible.value = true
}

const openEditModel = (model: ModelRecord) => {
  modelEditMode.value = true
  editingModelId.value = model.id
  pricingErrors.value = []
  modelForm.value = {
    provider: model.provider,
    model_name: model.model_name,
    display_name: model.display_name,
    description: model.description || '',
    tier: model.tier,
    capabilities: [...(model.capabilities || [])],
    // 后端 /1k 字符串 → 界面 /M number：perKToPerM 返回紧凑字符串，Number() 归一后再绑 a-input-number
    price_per_1k_tokens: Number(perKToPerM(model.price_per_1k_tokens)) || 0,
    input_price_per_1k_tokens: Number(perKToPerM(model.input_price_per_1k_tokens)) || 0,
    output_price_per_1k_tokens: Number(perKToPerM(model.output_price_per_1k_tokens)) || 0,
    input_cost_per_1k_tokens: Number(perKToPerM(model.input_cost_per_1k_tokens)) || 0,
    output_cost_per_1k_tokens: Number(perKToPerM(model.output_cost_per_1k_tokens)) || 0,
    peak_valley_enabled: toBool(model.peak_valley_enabled),
    cache_pricing_enabled: toBool(model.cache_pricing_enabled),
    peak_windows: model.peak_windows || '[]',
    input_cached_price_per_1k_tokens: Number(perKToPerM(model.input_cached_price_per_1k_tokens)) || 0,
    input_cached_cost_per_1k_tokens: Number(perKToPerM(model.input_cached_cost_per_1k_tokens)) || 0,
    peak_input_price_per_1k_tokens: Number(perKToPerM(model.peak_input_price_per_1k_tokens)) || 0,
    peak_input_cost_per_1k_tokens: Number(perKToPerM(model.peak_input_cost_per_1k_tokens)) || 0,
    peak_output_price_per_1k_tokens: Number(perKToPerM(model.peak_output_price_per_1k_tokens)) || 0,
    peak_output_cost_per_1k_tokens: Number(perKToPerM(model.peak_output_cost_per_1k_tokens)) || 0,
    peak_input_cached_price_per_1k_tokens: Number(perKToPerM(model.peak_input_cached_price_per_1k_tokens)) || 0,
    peak_input_cached_cost_per_1k_tokens: Number(perKToPerM(model.peak_input_cached_cost_per_1k_tokens)) || 0,
    valley_input_price_per_1k_tokens: Number(perKToPerM(model.valley_input_price_per_1k_tokens)) || 0,
    valley_input_cost_per_1k_tokens: Number(perKToPerM(model.valley_input_cost_per_1k_tokens)) || 0,
    valley_output_price_per_1k_tokens: Number(perKToPerM(model.valley_output_price_per_1k_tokens)) || 0,
    valley_output_cost_per_1k_tokens: Number(perKToPerM(model.valley_output_cost_per_1k_tokens)) || 0,
    valley_input_cached_price_per_1k_tokens: Number(perKToPerM(model.valley_input_cached_price_per_1k_tokens)) || 0,
    valley_input_cached_cost_per_1k_tokens: Number(perKToPerM(model.valley_input_cached_cost_per_1k_tokens)) || 0,
    max_input_tokens: model.max_input_tokens,
    max_output_tokens: model.max_output_tokens,
    fallback_model_id: model.fallback_model_id || '',
    priority: model.priority ?? 0,
    price_per_call: Number(model.price_per_call || 0) || 0,
    cost_per_call: Number(model.cost_per_call || 0) || 0,
    billing_unit: String(model.billing_unit || 'call'),
    quantity_tiers: Array.isArray((model as any).quantity_tiers)
      ? (model as any).quantity_tiers.map((x: any) => ({
          max: Number(x.max || 0),
          price: Number(x.price || 0),
          cost: Number(x.cost ?? x.price ?? 0),
          label: String(x.label || ''),
        }))
      : [],
    pricing_mode: String(
      model.pricing_mode
        || (Number(model.price_per_call || 0) > 0 ? 'per_call' : 'token'),
    ),
    peak_price_per_call: Number(model.peak_price_per_call || 0) || 0,
    peak_cost_per_call: Number(model.peak_cost_per_call || 0) || 0,
    valley_price_per_call: Number(model.valley_price_per_call || 0) || 0,
    valley_cost_per_call: Number(model.valley_cost_per_call || 0) || 0,
    model_type: model.model_type || 'chat',
    compatible_api: model.compatible_api || 'openai',
    embedding_dimension: Number(model.embedding_dimension || 0),
  }
  modelModalVisible.value = true
}

const submitModel = async () => {
  // 前端必填校验：避免空提交打到后端只得到笼统的「请求参数不完整」
  if (!modelForm.value.provider) {
    Message.warning(t('admin.models.messages.modelProviderRequired'))
    return false
  }
  if (!modelForm.value.model_name.trim()) {
    Message.warning(t('admin.models.messages.modelNameRequired'))
    return false
  }
  if (!modelForm.value.display_name.trim()) {
    Message.warning(t('admin.models.messages.modelDisplayNameRequired'))
    return false
  }
  if (!validatePeakWindows()) return false
  actionLoading.value = true
  pricingErrors.value = []
  try {
    const payload = { ...modelForm.value } as Record<string, unknown>
    // embedding_dimension 由后端自动探测，前端不传该字段
    delete payload.embedding_dimension
    // 无上下文概念的模型类型，强制 token 上限为 0，避免残留值干扰
    if (!hasContextField.value) {
      payload.max_input_tokens = 0
      payload.max_output_tokens = 0
    }
    payload.pricing_mode = modelForm.value.pricing_mode
    // 布尔字段按 bool 提交（与后端 AdminModelResp 契约一致，不再发 "true"/"false" 字符串）
    payload.peak_valley_enabled = Boolean(modelForm.value.peak_valley_enabled)
    // 按量分档：仅 per_call 形态提交；空数组表示清空档位
    payload.quantity_tiers = modelForm.value.pricing_mode === 'per_call'
      ? (modelForm.value.quantity_tiers || []).filter((x) => Number(x.max) > 0)
      : []
    // 单次价格为元/次，原值提交；缓存仅 token 形态使用
    ;[
      'price_per_call', 'cost_per_call',
      'peak_price_per_call', 'peak_cost_per_call',
      'valley_price_per_call', 'valley_cost_per_call',
    ].forEach((key) => {
      payload[key] = stringifyPriceField(payload[key])
    })
    payload.cache_pricing_enabled = modelForm.value.pricing_mode === 'per_call'
      ? false
      : Boolean(modelForm.value.cache_pricing_enabled)
    // 表单内 token 价格口径为 /M：无论当前形态都 ÷1000 换算回 /1k，
    // 避免单次形态保存时把隐藏的 token 价按 /M 原值写入（放大 1000 倍）。
    ;[...PRICING_FIELD_KEYS, ...FLAT_PRICE_FIELD_KEYS].forEach((key) => {
      payload[key] = stringifyPriceField(perMToPerK(payload[key]))
    })
    if (modelEditMode.value) {
      await updateModel(editingModelId.value, payload)
      Message.success(t('admin.models.messages.modelUpdated'))
    } else {
      await createModel(payload)
      Message.success(t('admin.models.messages.modelCreated'))
    }
    modelModalVisible.value = false
    await loadAll()
    return true
  } catch (error) {
    const message = getErrorMessage(error, t('admin.models.messages.saveModelFailed'))
    Message.error(message)
    // 双界校验（不亏损 / 不高于官方）失败时，把含「亏损/官方」的错误行展示到表单顶部 a-alert
    const pricingLines = message.split(/[\n；]+/).filter((line) => /亏损|官方/.test(line))
    if (pricingLines.length > 0) {
      pricingErrors.value = pricingLines
    }
    return false
  } finally {
    actionLoading.value = false
  }
}

const toggleModel = async (model: ModelRecord, enabled: boolean) => {
  actionLoading.value = true
  try {
    await setModelStatus(model.id, enabled)
    Message.success(enabled ? t('admin.models.messages.modelEnabled') : t('admin.models.messages.modelDisabled'))
    await loadAll()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.updateModelStatusFailed')))
  } finally {
    actionLoading.value = false
  }
}

const removeModel = async (model: ModelRecord) => {
  actionLoading.value = true
  try {
    await deleteModel(model.id)
    Message.success(t('admin.models.messages.modelDeleted'))
    await loadAll()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.deleteModelFailed')))
  } finally {
    actionLoading.value = false
  }
}

const openCreateKey = () => {
  keyEditMode.value = false
  editingKeyId.value = ''
  keyForm.value = { provider: providerOptions.value[0]?.name || '', key_alias: '', key_value: '', tenant_quota: '0.0000', model_id: '', effective_at: '', expires_at: '' }
  keyDateRange.value = []
  keyModalVisible.value = true
}

const openEditKey = (key: ModelKeyRecord) => {
  keyEditMode.value = true
  editingKeyId.value = key.id
  keyForm.value = {
    provider: key.provider,
    key_alias: key.key_alias || '',
    key_value: '',
    tenant_quota: String(key.tenant_quota || '0.0000'),
    model_id: String(key.model_id || ''),
    effective_at: String(key.effective_at || ''),
    expires_at: String(key.expires_at || ''),
  }
  const start = key.effective_at ? Number(key.effective_at) * 1000 : NaN
  const end = key.expires_at ? Number(key.expires_at) * 1000 : NaN
  keyDateRange.value = [Number.isFinite(start) ? start : 0, Number.isFinite(end) ? end : 0]
  keyModalVisible.value = true
}

const submitKey = async () => {
  if (!keyForm.value.key_alias.trim()) {
    Message.warning(t('admin.models.messages.keyAliasRequired'))
    return false
  }
  // 明文只在新建时要求填写：编辑态后端仅保留掩码，不回填明文
  if (!keyEditMode.value && !keyForm.value.key_value.trim()) {
    Message.warning(t('admin.models.messages.keyValueRequired'))
    return false
  }
  actionLoading.value = true
  try {
    const payload = { ...keyForm.value }
    if (keyDateRange.value.length === 2) {
      payload.effective_at = keyDateRange.value[0] ? String(Math.floor(keyDateRange.value[0] / 1000)) : ''
      payload.expires_at = keyDateRange.value[1] ? String(Math.floor(keyDateRange.value[1] / 1000)) : ''
    }
    if (keyEditMode.value) {
      await updateModelKey(editingKeyId.value, payload)
      Message.success(t('admin.models.messages.keyUpdated'))
    } else {
      await createModelKey(payload)
      Message.success(t('admin.models.messages.keyCreated'))
    }
    keyModalVisible.value = false
    await loadAll()
    return true
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.createKeyFailed')))
    return false
  } finally {
    actionLoading.value = false
  }
}

const toggleKey = async (key: ModelKeyRecord, enabled: boolean) => {
  actionLoading.value = true
  try {
    await setModelKeyStatus(key.id, enabled)
    Message.success(enabled ? t('admin.models.messages.keyEnabled') : t('admin.models.messages.keyDisabled'))
    await loadAll()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.updateKeyStatusFailed')))
  } finally {
    actionLoading.value = false
  }
}

const removeKey = async (key: ModelKeyRecord) => {
  actionLoading.value = true
  try {
    await deleteModelKey(key.id)
    Message.success(t('admin.models.messages.keyDeleted'))
    await loadAll()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.deleteKeyFailed')))
  } finally {
    actionLoading.value = false
  }
}

const openCreateTier = () => {
  tierEditMode.value = false
  editingTierCode.value = ''
  tierForm.value = {
    tier_code: '',
    tier_name: '',
    sort_order: 0,
    allowed_models: [],
    default_model: '',
  }
  tierModalVisible.value = true
}

const openEditTier = (tier: TierPolicy) => {
  tierEditMode.value = true
  editingTierCode.value = tier.tier_code
  tierForm.value = {
    tier_code: tier.tier_code,
    tier_name: tier.tier_name,
    sort_order: tier.sort_order,
    allowed_models: [...(tier.allowed_models || [])],
    default_model: tier.default_model,
  }
  tierModalVisible.value = true
}

const submitTier = async () => {
  // 前端必填校验：避免空提交打到后端（后端改业务异常前会 500，且文案不友好）
  if (!tierForm.value.tier_code.trim()) {
    Message.warning(t('admin.models.messages.tierCodeRequired'))
    return false
  }
  if (!tierForm.value.tier_name.trim()) {
    Message.warning(t('admin.models.messages.tierNameRequired'))
    return false
  }
  actionLoading.value = true
  try {
    if (tierEditMode.value) {
      await updateTierPolicy(editingTierCode.value, {
        tier_name: tierForm.value.tier_name,
        sort_order: tierForm.value.sort_order,
        allowed_models: tierForm.value.allowed_models,
        default_model: tierForm.value.default_model,
      })
      Message.success(t('admin.models.messages.tierUpdated'))
    } else {
      await createTierPolicy({
        tier_code: tierForm.value.tier_code,
        tier_name: tierForm.value.tier_name,
        sort_order: tierForm.value.sort_order,
        allowed_models: tierForm.value.allowed_models,
        default_model: tierForm.value.default_model,
      })
      Message.success(t('admin.models.messages.tierCreated'))
    }
    tierModalVisible.value = false
    await loadAll()
    return true
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.models.messages.updateTierFailed')))
    return false
  } finally {
    actionLoading.value = false
  }
}

const removeTier = async (tier: TierPolicy) => {
  actionLoading.value = true
  try {
    await deleteTierPolicy(tier.tier_code)
    Message.success(t('admin.models.messages.tierDeleted'))
    await loadAll()
  } catch (error) {
    Message.error(getErrorMessage(error, '删除档位失败'))
  } finally {
    actionLoading.value = false
  }
}

onMounted(() => {
  loadAll()
})
</script>

<template>
  <section class="space-y-6 p-6">
    <header>
      <h1 class="text-2xl font-semibold text-gray-900">{{ t('admin.models.title') }}</h1>
      <p class="mt-1 text-sm text-gray-500">{{ t('admin.models.description') }}</p>
    </header>

    <div class="grid gap-4 md:grid-cols-5">
      <article class="rounded-lg border bg-white p-4">
        <p class="text-sm text-gray-500">{{ t('admin.models.stats.modelTotal') }}</p>
        <strong class="text-xl">{{ stats.modelTotal }}</strong>
      </article>
      <article class="rounded-lg border bg-white p-4">
        <p class="text-sm text-gray-500">{{ t('admin.models.stats.modelEnabled') }}</p>
        <strong class="text-xl">{{ stats.modelEnabled }}</strong>
      </article>
      <article class="rounded-lg border bg-white p-4">
        <p class="text-sm text-gray-500">{{ t('admin.models.stats.keyTotal') }}</p>
        <strong class="text-xl">{{ stats.keyTotal }}</strong>
      </article>
      <article class="rounded-lg border bg-white p-4">
        <p class="text-sm text-gray-500">{{ t('admin.models.stats.tierTotal') }}</p>
        <strong class="text-xl">{{ stats.tierTotal }}</strong>
      </article>
    </div>

    <a-tabs v-model:active-key="activeTab" type="rounded">
      <a-tab-pane key="models" :title="t('admin.models.tabs.modelConfig')">
        <div class="mb-3 flex flex-wrap items-center justify-between gap-3">
          <div class="flex flex-wrap items-center gap-2">
            <a-select
              v-model="filterModelType"
              allow-clear
              :placeholder="t('admin.models.modelType')"
              style="width: 180px; max-width: 100%"
            >
              <a-option value="">{{ t('admin.models.filterTierAll') }}</a-option>
              <a-option v-for="type in MODEL_ONLY_TYPES" :key="type" :value="type">
                {{ t(`admin.models.modelTypeOptions.${type}`) }}
              </a-option>
            </a-select>
            <a-select
              v-model="filterTier"
              allow-clear
              allow-search
              :placeholder="t('admin.models.filterTierPlaceholder')"
              style="width: 240px; max-width: 100%"
            >
              <a-option value="">{{ t('admin.models.filterTierAll') }}</a-option>
              <a-option v-for="tier in tiers" :key="tier.tier_code" :value="tier.tier_code">
                {{ tier.tier_code }} - {{ tier.tier_name }}
              </a-option>
            </a-select>
          </div>
          <a-button type="primary" @click="openCreateModel">{{ t('admin.models.actions.createModel') }}</a-button>
        </div>
        <a-spin :loading="loading" class="block">
          <AppTableScroll>
          <div class="overflow-x-auto rounded-lg border bg-white">
            <table class="models-table w-full min-w-[1280px] text-left text-sm">
              <thead class="bg-gray-50 text-gray-500">
                <tr>
                  <th class="p-3">{{ t('admin.models.columns.provider') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.modelName') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.displayName') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.description') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.tier') }}</th>
                  <th class="p-3">
                    <a-tooltip :content="t('admin.models.columns.priceUnitHint')" position="bottom" mini>
                      <span class="cursor-help">{{ t('admin.models.columns.pricing') }}</span>
                    </a-tooltip>
                  </th>
                  <th class="p-3">{{ t('admin.models.columns.margin') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.capabilities') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.maxInputTokens') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.maxOutputTokens') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.status') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.actions') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-if="!models.length">
                  <td class="p-6 text-center text-gray-400" colspan="12">{{ t('admin.models.empty.models') }}</td>
                </tr>
                <tr v-for="model in models" :key="model.id" class="border-t">
                  <td class="p-3">{{ model.provider }}</td>
                  <td class="p-3">{{ model.model_name }}</td>
                  <td class="p-3">{{ model.display_name || '-' }}</td>
                  <td class="p-3 max-w-[200px]">
                    <a-tooltip v-if="model.description" :content="model.description" position="tl" mini>
                      <span class="inline-block max-w-[180px] truncate align-bottom text-gray-600">{{ model.description }}</span>
                    </a-tooltip>
                    <span v-else class="text-gray-400">-</span>
                  </td>
                  <td class="p-3">{{ getTierLabel(model.tier) }}</td>
                  <td class="p-3">
                    <div class="flex flex-col gap-1 text-xs">
                      <template v-if="pricingBlockOf(model).lines.length || pricingBlockOf(model).cached">
                        <div
                          v-for="line in pricingBlockOf(model).lines"
                          :key="line.label"
                          class="flex items-center gap-1 whitespace-nowrap"
                        >
                          <a-tag
                            size="small"
                            :color="line.tone === 'peak' ? 'purple' : line.tone === 'valley' ? 'gray' : 'arcoblue'"
                          >{{ line.label }}</a-tag>
                          <span class="text-gray-400">{{ t('admin.models.columns.sellAbbr') }}</span>
                          <code class="font-mono text-gray-700">¥{{ line.sell }}</code>
                          <span class="text-gray-400">{{ t('admin.models.columns.costAbbr') }}</span>
                          <code class="font-mono text-amber-600">¥{{ line.cost }}</code>
                        </div>
                        <div v-if="pricingBlockOf(model).cached" class="flex items-center gap-1 whitespace-nowrap">
                          <a-tag size="small" color="cyan">{{ t('admin.models.columns.cacheHit') }}</a-tag>
                          <span class="text-gray-400">{{ t('admin.models.columns.sellAbbr') }}</span>
                          <code class="font-mono text-gray-700">¥{{ pricingBlockOf(model).cached!.sell }}</code>
                          <span class="text-gray-400">{{ t('admin.models.columns.costAbbr') }}</span>
                          <code class="font-mono text-amber-600">¥{{ pricingBlockOf(model).cached!.cost }}</code>
                        </div>
                      </template>
                      <span v-else class="text-gray-400">-</span>
                    </div>
                  </td>
                  <td class="p-3 text-right">
                    <a-tooltip :content="t('admin.models.columns.marginHint')" position="left">
                      <a-tag :color="marginOf(model) >= 0 ? 'green' : 'red'">{{ marginOf(model) >= 0 ? '+' : '' }}{{ marginOf(model).toFixed(0) }}%</a-tag>
                    </a-tooltip>
                  </td>
                  <td class="p-3">
                    <a-tag v-for="cap in model.capabilities" :key="cap" size="small" color="arcoblue">{{ cap }}</a-tag>
                    <span v-if="!model.capabilities?.length" class="text-gray-400">-</span>
                  </td>
                  <td class="p-3">{{ CONTEXT_LESS_MODEL_TYPES.includes(model.model_type || '') ? '-' : model.max_input_tokens }}</td>
                  <td class="p-3">{{ CONTEXT_LESS_MODEL_TYPES.includes(model.model_type || '') ? '-' : model.max_output_tokens }}</td>
                  <td class="p-3">
                    <a-switch
                      :model-value="model.status === 'active'"
                      :loading="actionLoading"
                      @change="(v: string | number | boolean) => toggleModel(model, Boolean(v))"
                    />
                  </td>
                  <td class="p-3">
                    <a-space>
                      <a-button size="mini" @click="openEditModel(model)">{{ t('admin.models.actions.edit') }}</a-button>
                      <a-popconfirm :content="t('admin.models.messages.deleteModelConfirm')" @ok="removeModel(model)"><a-button size="mini" status="danger">{{ t('admin.models.actions.delete') }}</a-button></a-popconfirm>
                    </a-space>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          </AppTableScroll>
        </a-spin>
        <div class="mt-3 flex justify-end">
          <AppPagination
            v-if="modelPaginator.total_record > 0"
            :current="modelPaginator.current_page"
            :page-size="modelPaginator.page_size"
            :total="modelPaginator.total_record"
            @change="onModelPageChange"
            @page-size-change="onModelPageSizeChange"
          />
        </div>
      </a-tab-pane>

      <a-tab-pane key="keys" :title="t('admin.models.tabs.apiKeys')">
        <div class="mb-3 flex items-center justify-between gap-3">
          <a-button type="primary" @click="openCreateKey">{{ t('admin.models.actions.createKey') }}</a-button>
        </div>
        <a-spin :loading="loading" class="block">
          <div class="overflow-hidden rounded-lg border bg-white">
            <table class="w-full text-left text-sm">
              <thead class="bg-gray-50 text-gray-500">
                <tr>
                  <th class="p-3">{{ t('admin.models.columns.provider') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.alias') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.keyMask') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.tenantQuota') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.failureCount') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.status') }}</th>
                  <th class="p-3">{{ t('admin.models.columns.actions') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-if="!keys.length">
                  <td class="p-6 text-center text-gray-400" colspan="7">{{ t('admin.models.empty.keys') }}</td>
                </tr>
                <tr v-for="key in keys" :key="key.id" class="border-t">
                  <td class="p-3">
                    <div>{{ keySourceName(key) }}</div>
                    <div v-if="key.key_alias && key.key_alias !== key.provider" class="text-xs text-gray-400">{{ key.key_alias }}</div>
                  </td>
                  <td class="p-3">{{ key.key_alias }}</td>
                  <td class="p-3 font-mono">{{ key.key_mask }}</td>
                  <td class="p-3">{{ key.tenant_quota }}</td>
                  <td class="p-3">{{ key.failure_count }}</td>
                  <td class="p-3">
                    <a-switch
                      :model-value="key.status === 'active'"
                      :loading="actionLoading"
                      @change="(v: string | number | boolean) => toggleKey(key, Boolean(v))"
                    />
                  </td>
                  <td class="p-3">
                    <a-popconfirm :content="t('admin.models.messages.deleteKeyConfirm')" @ok="removeKey(key)"><a-button size="mini" status="danger">{{ t('admin.models.actions.delete') }}</a-button></a-popconfirm>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </a-spin>
        <div class="mt-3 flex justify-end">
          <AppPagination
            v-if="keyPaginator.total_record > 0"
            :current="keyPaginator.current_page"
            :page-size="keyPaginator.page_size"
            :total="keyPaginator.total_record"
            @change="onKeyPageChange"
            @page-size-change="onKeyPageSizeChange"
          />
        </div>
      </a-tab-pane>

      <a-tab-pane key="tiers" :title="t('admin.models.tabs.modelTiers')">
        <div class="mb-3 flex justify-end">
          <a-button type="primary" @click="openCreateTier">创建档位</a-button>
        </div>
        <a-spin :loading="loading" class="block">
          <div class="overflow-hidden rounded-lg border bg-white">
            <table class="w-full text-left text-sm">
              <thead class="bg-gray-50 text-gray-500">
                <tr>
                  <th class="p-3">档位标识</th>
                  <th class="p-3">档位名称</th>
                  <th class="p-3">排序</th>
                  <th class="p-3">允许的模型</th>
                  <th class="p-3">默认模型</th>
                  <th class="p-3">{{ t('admin.models.columns.actions') }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-if="!tiers.length">
                  <td class="p-6 text-center text-gray-400" colspan="6">{{ t('admin.models.empty.tiers') }}</td>
                </tr>
                <tr v-for="tier in tiers" :key="tier.id" class="border-t">
                  <td class="p-3">{{ tier.tier_code }}</td>
                  <td class="p-3">{{ tier.tier_name || '-' }}</td>
                  <td class="p-3">{{ tier.sort_order ?? 0 }}</td>
                  <td class="p-3">
                    <a-tag v-for="mId in tier.allowed_models" :key="mId" size="small">
                      {{ models.find(m => m.id === mId)?.display_name || models.find(m => m.id === mId)?.model_name || mId }}
                    </a-tag>
                    <span v-if="!tier.allowed_models?.length" class="text-gray-400">-</span>
                  </td>
                  <td class="p-3">
                    {{ models.find(m => m.id === tier.default_model)?.display_name || models.find(m => m.id === tier.default_model)?.model_name || tier.default_model || '-' }}
                  </td>
                  <td class="p-3">
                    <a-space>
                      <a-button size="mini" @click="openEditTier(tier)">{{ t('admin.models.actions.edit') }}</a-button>
                      <a-popconfirm :content="t('admin.models.messages.deleteTierConfirm')" @ok="removeTier(tier)"><a-button size="mini" status="danger">{{ t('admin.models.actions.delete') }}</a-button></a-popconfirm>
                    </a-space>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </a-spin>
      </a-tab-pane>
    </a-tabs>

    <a-modal
      v-model:visible="modelModalVisible"
      :title="modelEditMode ? t('admin.models.modelModal.editTitle') : t('admin.models.actions.createModel')"
      :ok-loading="actionLoading"
      :mask-closable="false"
      @before-ok="submitModel"
    >
      <a-form :model="modelForm" layout="vertical">
        <a-alert v-for="err in pricingErrors" :key="err" type="error" show-icon class="mb-3">{{ err }}</a-alert>
        <a-form-item :label="t('admin.models.columns.provider')" field="provider">
          <a-select v-model="modelForm.provider" allow-search>
            <a-option
              v-if="modelForm.provider && !providerOptions.some((item) => item.name === modelForm.provider)"
              :value="modelForm.provider"
            >
              {{ modelForm.provider }}（{{ t('admin.models.fields.providerDisabled') }}）
            </a-option>
            <a-option v-for="p in providerOptions" :key="p.id" :value="p.name">
              <a-tooltip :content="p.description || t('admin.models.noDescription')" position="tr" mini>
                <div>{{ p.label || p.name }}</div>
              </a-tooltip>
            </a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.models.modelType')" field="model_type">
          <a-select v-model="modelForm.model_type">
            <a-option v-for="mt in filteredModelTypeOptions" :key="mt" :value="mt">{{ t(`admin.models.modelTypeOptions.${mt}`) }}</a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.models.compatibleApi')" field="compatible_api">
          <a-select v-model="modelForm.compatible_api">
            <a-option v-for="api in COMPATIBLE_APIS" :key="api" :value="api">{{ t(`admin.models.compatibleApiOptions.${api}`) }}</a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.models.baseUrlFromProvider')" field="base_url">
          <a-input :model-value="selectedProviderBaseUrl" disabled />
        </a-form-item>
        <a-form-item :label="t('admin.models.columns.modelName')" field="model_name">
          <a-input v-model="modelForm.model_name" :placeholder="t('admin.models.modelModal.placeholders.modelName')" />
        </a-form-item>
        <a-form-item :label="t('admin.models.columns.displayName')" field="display_name">
          <a-input v-model="modelForm.display_name" :placeholder="t('admin.models.modelModal.placeholders.displayName')" />
        </a-form-item>
        <a-form-item :label="t('admin.models.columns.description')" field="description">
          <a-textarea v-model="modelForm.description" :auto-size="{ minRows: 2, maxRows: 4 }" :placeholder="t('admin.models.modelModal.placeholders.description')" :max-length="500" show-word-limit />
        </a-form-item>
        <a-form-item :label="t('admin.models.columns.tier')" field="tier">
          <a-select v-model="modelForm.tier" allow-search>
            <a-option v-for="tier in tiers" :key="tier.tier_code" :value="tier.tier_code">
              {{ tier.tier_code }} - {{ tier.tier_name }}
            </a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.models.columns.capabilities')" field="capabilities">
          <a-input-tag v-model="modelForm.capabilities" :placeholder="t('admin.models.modelModal.placeholders.capabilities')" allow-clear />
        </a-form-item>
        <div class="form-group">
          <h4 class="form-group-title">{{ t('admin.models.groups.pricingModeTitle') }}</h4>
          <p class="form-group-desc">{{ t('admin.models.groups.pricingModeDesc') }}</p>
          <a-form-item :label="t('admin.models.groups.pricingModeLabel')" field="pricing_mode">
            <a-radio-group v-model="modelForm.pricing_mode" @change="handlePricingModeChange">
              <a-radio value="token">{{ t('admin.models.groups.pricingModeToken') }}</a-radio>
              <a-radio value="per_call">{{ t('admin.models.groups.pricingModePerCall') }}</a-radio>
            </a-radio-group>
          </a-form-item>
          <a-form-item
            v-if="modelForm.pricing_mode === 'per_call'"
            :label="t('admin.models.groups.billingUnit')"
            field="billing_unit"
          >
            <a-select v-model="modelForm.billing_unit" style="width: 200px">
              <a-option value="call">{{ t('admin.models.pricing.units.call') }}</a-option>
              <a-option value="second">{{ t('admin.models.pricing.units.second') }}</a-option>
              <a-option value="minute">{{ t('admin.models.pricing.units.minute') }}</a-option>
              <a-option value="image">{{ t('admin.models.pricing.units.image') }}</a-option>
              <a-option value="video">{{ t('admin.models.pricing.units.video') }}</a-option>
            </a-select>
          </a-form-item>
        </div>
        <div class="form-group">
          <h4 class="form-group-title">
            {{
              modelForm.pricing_mode === 'per_call'
                ? t('admin.models.groups.perCallPrice', { unit: unitLabelOf(modelForm.billing_unit) })
                : t('admin.models.groups.sellPrice')
            }}
          </h4>
          <p class="form-group-desc">
            {{
              modelForm.pricing_mode === 'per_call'
                ? t('admin.models.groups.perCallPriceDesc', { unit: unitLabelOf(modelForm.billing_unit) })
                : t('admin.models.groups.sellPriceDesc')
            }}
          </p>
          <!-- 谷峰开关放在价格之前：关闭时只显示单档价，打开后才出现峰/谷价 -->
          <a-form-item :label="t('admin.models.groups.peakValleySwitch')" field="peak_valley_enabled">
            <a-switch v-model="modelForm.peak_valley_enabled" class="peak-valley-switch" />
          </a-form-item>
          <!-- 常规（按 Token）：单档价格 -->
          <div v-if="modelForm.pricing_mode === 'token' && !modelForm.peak_valley_enabled" class="pricing-grid">
            <div class="pricing-cell">
              <div class="pricing-cell-label">{{ t('admin.models.fields.inputPrice') }}</div>
              <a-input-number v-model="modelForm.input_price_per_1k_tokens" name="input_price_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.modelModal.placeholders.inputPrice')" class="w-full">
                <template #prefix><span class="text-gray-400">¥</span></template>
              </a-input-number>
            </div>
            <div class="pricing-cell">
              <div class="pricing-cell-label">{{ t('admin.models.fields.inputCost') }}</div>
              <a-input-number v-model="modelForm.input_cost_per_1k_tokens" name="input_cost_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.modelModal.placeholders.inputCost')" class="w-full">
                <template #prefix><span class="text-gray-400">¥</span></template>
              </a-input-number>
            </div>
            <div class="pricing-cell">
              <div class="pricing-cell-label">{{ t('admin.models.fields.outputPrice') }}</div>
              <a-input-number v-model="modelForm.output_price_per_1k_tokens" name="output_price_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.modelModal.placeholders.outputPrice')" class="w-full">
                <template #prefix><span class="text-gray-400">¥</span></template>
              </a-input-number>
            </div>
            <div class="pricing-cell">
              <div class="pricing-cell-label">{{ t('admin.models.fields.outputCost') }}</div>
              <a-input-number v-model="modelForm.output_cost_per_1k_tokens" name="output_cost_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.modelModal.placeholders.outputCost')" class="w-full">
                <template #prefix><span class="text-gray-400">¥</span></template>
              </a-input-number>
            </div>
          </div>
          <!-- 常规（按 Token）：谷峰价格 -->
          <template v-else-if="modelForm.pricing_mode === 'token'">
            <h5 class="form-subgroup-title flex items-center gap-1.5">
              <a-tag size="small" color="purple">{{ t('admin.models.pricingMode.peakTagLabel') }}</a-tag>
              {{ t('admin.models.pricingMode.peakTitle') }}
            </h5>
            <div class="pricing-grid">
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.inputPrice') }}</div>
                <a-input-number v-model="modelForm.peak_input_price_per_1k_tokens" name="peak_input_price_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.peakInputPricePlaceholder')" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.inputCost') }}</div>
                <a-input-number v-model="modelForm.peak_input_cost_per_1k_tokens" name="peak_input_cost_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.peakInputCostPlaceholder')" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.outputPrice') }}</div>
                <a-input-number v-model="modelForm.peak_output_price_per_1k_tokens" name="peak_output_price_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.peakOutputPricePlaceholder')" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.outputCost') }}</div>
                <a-input-number v-model="modelForm.peak_output_cost_per_1k_tokens" name="peak_output_cost_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.peakOutputCostPlaceholder')" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
            </div>
            <h5 class="form-subgroup-title flex items-center gap-1.5">
              <a-tag size="small">{{ t('admin.models.pricingMode.valleyTagLabel') }}</a-tag>
              {{ t('admin.models.pricingMode.valleyTitle') }}
            </h5>
            <div class="pricing-grid">
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.inputPrice') }}</div>
                <a-input-number v-model="modelForm.valley_input_price_per_1k_tokens" name="valley_input_price_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.valleyInputPricePlaceholder')" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.inputCost') }}</div>
                <a-input-number v-model="modelForm.valley_input_cost_per_1k_tokens" name="valley_input_cost_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.valleyInputCostPlaceholder')" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.outputPrice') }}</div>
                <a-input-number v-model="modelForm.valley_output_price_per_1k_tokens" name="valley_output_price_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.valleyOutputPricePlaceholder')" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.outputCost') }}</div>
                <a-input-number v-model="modelForm.valley_output_cost_per_1k_tokens" name="valley_output_cost_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.valleyOutputCostPlaceholder')" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
            </div>
          </template>
          <!-- 单次（按次）：单档价格 -->
          <div v-else-if="!modelForm.peak_valley_enabled" class="pricing-grid">
            <div class="pricing-cell">
              <div class="pricing-cell-label">{{ t('admin.models.fields.pricePerCall', { unit: unitLabelOf(modelForm.billing_unit) }) }}</div>
              <a-input-number v-model="modelForm.price_per_call" name="price_per_call" :min="0" :precision="6" class="w-full">
                <template #prefix><span class="text-gray-400">¥</span></template>
              </a-input-number>
            </div>
            <div class="pricing-cell">
              <div class="pricing-cell-label">{{ t('admin.models.fields.costPerCall', { unit: unitLabelOf(modelForm.billing_unit) }) }}</div>
              <a-input-number v-model="modelForm.cost_per_call" name="cost_per_call" :min="0" :precision="6" class="w-full">
                <template #prefix><span class="text-gray-400">¥</span></template>
              </a-input-number>
            </div>
          </div>
          <!-- 按量分档：可选。留空则用上面的单一单价 -->
          <div v-if="modelForm.pricing_mode === 'per_call'" class="mt-4">
            <div class="flex items-center justify-between mb-2">
              <div class="text-sm font-medium">{{ t('admin.models.pricing.quantityTiers.title') }}</div>
              <AppButton size="mini" variant="outline" @click="modelForm.quantity_tiers.push({ max: 0, price: 0, cost: 0, label: '' })">
                {{ t('admin.models.pricing.quantityTiers.add') }}
              </AppButton>
            </div>
            <div class="text-xs text-gray-500 mb-2">{{ t('admin.models.pricing.quantityTiers.hint') }}</div>
            <div v-if="!modelForm.quantity_tiers.length" class="text-xs text-gray-400">
              {{ t('admin.models.pricing.quantityTiers.empty') }}
            </div>
            <div v-for="(tier, idx) in modelForm.quantity_tiers" :key="idx" class="pricing-grid items-end mb-2">
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.pricing.quantityTiers.max') }}</div>
                <a-input-number v-model="tier.max" :min="0" :precision="2" class="w-full" />
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.pricing.quantityTiers.price') }}</div>
                <a-input-number v-model="tier.price" :min="0" :precision="6" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.pricing.quantityTiers.cost') }}</div>
                <a-input-number v-model="tier.cost" :min="0" :precision="6" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.pricing.quantityTiers.label') }}</div>
                <a-input v-model="tier.label" class="w-full" />
              </div>
              <div class="pricing-cell">
                <AppButton size="mini" variant="text" status="danger" iconOnly @click="modelForm.quantity_tiers.splice(idx, 1)">
                  <template #icon><icon-delete /></template>
                </AppButton>
              </div>
            </div>
          </div>
          <!-- 单次（按次）：谷峰价格（仅在开关打开时显示；此前 v-else 误挂到
               数量分档的 v-if 上，导致 token 模式同时出现按次峰谷，按次模式反而看不到） -->
          <template v-if="modelForm.pricing_mode === 'per_call' && modelForm.peak_valley_enabled">
            <h5 class="form-subgroup-title flex items-center gap-1.5">
              <a-tag size="small" color="purple">{{ t('admin.models.pricingMode.peakTagLabel') }}</a-tag>
              {{ t('admin.models.pricingMode.peakTitlePerCall', { unit: unitLabelOf(modelForm.billing_unit) }) }}
            </h5>
            <div class="pricing-grid">
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.pricePerCall', { unit: unitLabelOf(modelForm.billing_unit) }) }}</div>
                <a-input-number v-model="modelForm.peak_price_per_call" name="peak_price_per_call" :min="0" :precision="6" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.costPerCall', { unit: unitLabelOf(modelForm.billing_unit) }) }}</div>
                <a-input-number v-model="modelForm.peak_cost_per_call" name="peak_cost_per_call" :min="0" :precision="6" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
            </div>
            <h5 class="form-subgroup-title flex items-center gap-1.5">
              <a-tag size="small">{{ t('admin.models.pricingMode.valleyTagLabel') }}</a-tag>
              {{ t('admin.models.pricingMode.valleyTitlePerCall', { unit: unitLabelOf(modelForm.billing_unit) }) }}
            </h5>
            <div class="pricing-grid">
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.pricePerCall', { unit: unitLabelOf(modelForm.billing_unit) }) }}</div>
                <a-input-number v-model="modelForm.valley_price_per_call" name="valley_price_per_call" :min="0" :precision="6" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.fields.costPerCall', { unit: unitLabelOf(modelForm.billing_unit) }) }}</div>
                <a-input-number v-model="modelForm.valley_cost_per_call" name="valley_cost_per_call" :min="0" :precision="6" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
            </div>
          </template>
          <!-- 缓存命中计价（仅常规形态） -->
          <a-form-item
            v-if="modelForm.pricing_mode === 'token'"
            :label="t('admin.models.pricingMode.cacheSplit')"
            :tooltip="t('admin.models.pricingMode.cacheSplitTooltip')"
            field="cache_pricing_enabled"
          >
            <a-switch v-model="modelForm.cache_pricing_enabled" class="cache-split-switch" />
          </a-form-item>
          <template v-if="modelForm.pricing_mode === 'token' && modelForm.cache_pricing_enabled">
            <template v-if="modelForm.peak_valley_enabled">
              <h5 class="form-subgroup-title flex items-center gap-1.5">
                <a-tag size="small" color="purple">{{ t('admin.models.pricingMode.peakTagLabel') }}</a-tag>
                {{ t('admin.models.pricingMode.cachedTitle') }}
              </h5>
              <div class="pricing-grid-2">
                <div class="pricing-cell">
                  <div class="pricing-cell-label">{{ t('admin.models.pricingMode.cachedInputPriceLabel') }}</div>
                  <a-input-number v-model="modelForm.peak_input_cached_price_per_1k_tokens" name="peak_input_cached_price_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.peakCachedPricePlaceholder')" class="w-full">
                    <template #prefix><span class="text-gray-400">¥</span></template>
                  </a-input-number>
                </div>
                <div class="pricing-cell">
                  <div class="pricing-cell-label">{{ t('admin.models.pricingMode.cachedInputCostLabel') }}</div>
                  <a-input-number v-model="modelForm.peak_input_cached_cost_per_1k_tokens" name="peak_input_cached_cost_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.peakCachedCostPlaceholder')" class="w-full">
                    <template #prefix><span class="text-gray-400">¥</span></template>
                  </a-input-number>
                </div>
              </div>
              <h5 class="form-subgroup-title flex items-center gap-1.5">
                <a-tag size="small">{{ t('admin.models.pricingMode.valleyTagLabel') }}</a-tag>
                {{ t('admin.models.pricingMode.cachedTitle') }}
              </h5>
              <div class="pricing-grid-2">
                <div class="pricing-cell">
                  <div class="pricing-cell-label">{{ t('admin.models.pricingMode.cachedInputPriceLabel') }}</div>
                  <a-input-number v-model="modelForm.valley_input_cached_price_per_1k_tokens" name="valley_input_cached_price_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.valleyCachedPricePlaceholder')" class="w-full">
                    <template #prefix><span class="text-gray-400">¥</span></template>
                  </a-input-number>
                </div>
                <div class="pricing-cell">
                  <div class="pricing-cell-label">{{ t('admin.models.pricingMode.cachedInputCostLabel') }}</div>
                  <a-input-number v-model="modelForm.valley_input_cached_cost_per_1k_tokens" name="valley_input_cached_cost_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.valleyCachedCostPlaceholder')" class="w-full">
                    <template #prefix><span class="text-gray-400">¥</span></template>
                  </a-input-number>
                </div>
              </div>
            </template>
            <div v-else class="pricing-grid-2">
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.pricingMode.cachedInputPriceLabel') }}</div>
                <a-input-number v-model="modelForm.input_cached_price_per_1k_tokens" name="input_cached_price_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.cachedInputPricePlaceholder')" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
              <div class="pricing-cell">
                <div class="pricing-cell-label">{{ t('admin.models.pricingMode.cachedInputCostLabel') }}</div>
                <a-input-number v-model="modelForm.input_cached_cost_per_1k_tokens" name="input_cached_cost_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.pricingMode.cachedInputCostPlaceholder')" class="w-full">
                  <template #prefix><span class="text-gray-400">¥</span></template>
                </a-input-number>
              </div>
            </div>
          </template>
          <a-button
            v-if="modelForm.pricing_mode === 'token'"
            type="outline"
            class="mt-2"
            :loading="pricingPreviewLoading"
            @click="openPricingSuggest"
          >
            {{ t('admin.models.pricingMode.applySuggest') }}
          </a-button>
          <template v-if="modelForm.peak_valley_enabled">
            <a-alert v-if="peakWindowsWarnings.length" type="warning" show-icon class="mb-3 mt-3">
              {{ t('admin.models.pricingMode.windowsParseError') }}
            </a-alert>
            <a-form-item field="peak_windows">
              <template #label>
                <span class="flex items-center gap-1.5">
                  {{ t('admin.models.pricingMode.windowsLabel') }}
                  <a-tag size="small" color="purple">{{ t('admin.models.pricingMode.peakTagLabel') }}</a-tag>
                  <span class="text-xs font-normal text-gray-400">{{ t('admin.models.pricingMode.windowsLabelHint') }}</span>
                </span>
              </template>
              <div class="w-full rounded border border-dashed border-gray-300 p-3">
                <div class="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1 rounded bg-gray-50 px-3 py-2 text-xs text-gray-600">
                  <span class="flex items-center gap-1.5">
                    <span class="inline-block h-2.5 w-2.5 rounded-full bg-purple-500"></span>
                    {{ t('admin.models.pricingMode.peakLegend') }}
                  </span>
                  <span class="flex items-center gap-1.5">
                    <span class="inline-block h-2.5 w-2.5 rounded-full bg-gray-300"></span>
                    {{ t('admin.models.pricingMode.valleyLegend') }}
                  </span>
                </div>
                <p class="mb-2 text-xs text-gray-500">{{ t('admin.models.pricingMode.peakWindowsTip') }}</p>
                <div v-if="peakWindowRows.length === 0" class="rounded border border-dashed border-purple-200 bg-purple-50 py-3 text-center text-xs text-gray-500">
                  <a-tag size="small" color="purple" class="mr-1">{{ t('admin.models.pricingMode.peakTagLabel') }}</a-tag>
                  {{ t('admin.models.pricingMode.emptyWindows') }}
                </div>
                <div v-else class="space-y-2">
                  <div v-for="(row, index) in peakWindowRows" :key="index" class="window-row flex flex-wrap items-center gap-2 rounded border border-purple-100 bg-purple-50/40 px-2 py-1.5">
                    <a-tag size="small" color="purple" class="shrink-0">{{ t('admin.models.pricingMode.peakTagLabel') }}</a-tag>
                    <span class="text-xs text-gray-500">{{ t('admin.models.pricingMode.daysLabel') }}</span>
                    <div class="w-48">
                      <a-select
                        :model-value="row.days"
                        multiple
                        :placeholder="t('admin.models.pricingMode.daysPlaceholder')"
                        size="small"
                        class="w-full"
                        @change="(value: unknown) => onPeakWindowDaysChange(index, value)"
                      >
                        <a-option v-for="day in WEEKDAY_OPTIONS" :key="day.value" :value="day.value">{{ t(`admin.models.pricingMode.weekdays.${day.value}`) }}</a-option>
                      </a-select>
                    </div>
                    <span class="text-xs text-gray-500">{{ t('admin.models.pricingMode.startLabel') }}</span>
                    <div class="w-28">
                      <a-time-picker :model-value="row.start" format="HH:mm" size="small" class="w-full" @change="(value: unknown) => onPeakWindowStartChange(index, value)" />
                    </div>
                    <span class="text-xs text-gray-500">{{ t('admin.models.pricingMode.endLabel') }}</span>
                    <div class="w-28">
                      <a-time-picker :model-value="row.end" format="HH:mm" size="small" class="w-full" @change="(value: unknown) => onPeakWindowEndChange(index, value)" />
                    </div>
                    <a-button type="text" size="small" status="danger" @click="removePeakWindow(index)">
                      {{ t('admin.models.pricingMode.removeWindow') }}
                    </a-button>
                  </div>
                </div>
                <div class="mt-2">
                  <a-button size="small" type="outline" @click="addPeakWindow">
                    {{ t('admin.models.pricingMode.addWindow') }}
                  </a-button>
                  <a-button size="small" class="ml-2" @click="applyProviderDefaultWindows">
                    {{ t('admin.models.pricingMode.providerDefaults') }}
                  </a-button>
                </div>
              </div>
            </a-form-item>
          </template>
        </div>
        <a-alert v-if="modelForm.peak_valley_enabled" type="info" show-icon class="mb-2">
          {{
            t(
              modelForm.pricing_mode === 'per_call'
                ? 'admin.models.groups.peakValleyInlineHintPerCall'
                : 'admin.models.groups.peakValleyInlineHint',
              { unit: unitLabelOf(modelForm.billing_unit) },
            )
          }}
        </a-alert>
        <a-alert v-if="marginPreview !== null" :type="marginPercent >= 0 ? 'success' : 'warning'" show-icon>
          <a-tooltip :content="t('admin.models.groups.marginTooltip', { margin: formatSigned(marginPreview) })">
            <span class="font-medium">{{ t('admin.models.groups.marginPreview', { percent: formatSigned(marginPercent) }) }}</span>
          </a-tooltip>
        </a-alert>
        <div v-if="modelForm.pricing_mode === 'token'" class="form-group">
          <h4 class="form-group-title">{{ t('admin.models.groups.fallback') }}</h4>
          <p class="form-group-desc">{{ t('admin.models.groups.fallbackDesc') }}</p>
          <a-alert v-if="splitSellPriceActive" type="info" show-icon class="mb-2">{{ t('admin.models.groups.fallbackInactiveAlert') }}</a-alert>
          <a-form-item :label="t('admin.models.fields.pricePer1k')" field="price_per_1k_tokens">
            <a-input-number v-model="modelForm.price_per_1k_tokens" name="price_per_1k_tokens" :min="0" :precision="6" :placeholder="t('admin.models.modelModal.placeholders.price')" class="w-full">
              <template #prefix><span class="text-gray-400">¥</span></template>
            </a-input-number>
          </a-form-item>
        </div>
        <a-form-item
          v-if="hasContextField"
          :label="t('admin.models.fields.maxInputTokens')"
          field="max_input_tokens"
        >
          <a-input-number
            v-model="modelForm.max_input_tokens"
            :min="0"
            :step="1024"
            :placeholder="t('admin.models.modelModal.placeholders.maxInputTokens')"
            class="w-full"
          />
          <div class="mt-2 flex flex-wrap gap-1.5">
            <a-tag
              v-for="preset in MAX_TOKENS_PRESETS"
              :key="preset.value"
              :checkable="true"
              :checked="modelForm.max_input_tokens === preset.value"
              size="small"
              @click="modelForm.max_input_tokens = preset.value"
            >
              {{ preset.label }}
            </a-tag>
          </div>
        </a-form-item>
        <a-form-item
          v-if="hasContextField"
          :label="t('admin.models.fields.maxOutputTokens')"
          field="max_output_tokens"
        >
          <a-input-number
            v-model="modelForm.max_output_tokens"
            :min="0"
            :step="512"
            :placeholder="t('admin.models.modelModal.placeholders.maxOutputTokens')"
            class="w-full"
          />
          <div class="mt-2 flex flex-wrap gap-1.5">
            <a-tag
              v-for="preset in OUTPUT_TOKENS_PRESETS"
              :key="preset.value"
              :checkable="true"
              :checked="modelForm.max_output_tokens === preset.value"
              size="small"
              @click="modelForm.max_output_tokens = preset.value"
            >
              {{ preset.label }}
            </a-tag>
          </div>
        </a-form-item>
        <a-form-item
          v-if="modelForm.model_type === 'embedding'"
          :label="t('admin.models.fields.embeddingDimension')"
          field="embedding_dimension"
        >
          <a-input
            :model-value="modelForm.embedding_dimension > 0
              ? `${modelForm.embedding_dimension} ${t('admin.models.embeddingDimensionHints.probedSuffix')}`
              : t('admin.models.embeddingDimensionHints.probing')"
            readonly
          />
          <template #extra>{{ t('admin.models.embeddingDimensionHints.autoProbeHint') }}</template>
        </a-form-item>
        <a-form-item :label="t('admin.models.fields.fallbackModelId')" field="fallback_model_id">
          <a-select v-model="modelForm.fallback_model_id" allow-clear allow-search>
            <a-option
              v-for="option in modelOnlyList.filter((item) => item.id !== editingModelId)"
              :key="option.id"
              :value="option.id"
            >
              {{ option.display_name || option.model_name }}
            </a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.models.fields.priority')" field="priority">
          <a-input-number v-model="modelForm.priority" :min="0" :step="1" />
          <template #extra>{{ t('admin.models.fields.priorityHint') }}</template>
        </a-form-item>
      </a-form>
    </a-modal>

    <a-modal
      v-model:visible="pricingPreviewVisible"
      :title="t('admin.models.pricingMode.previewTitle')"
      :ok-loading="pricingPreviewLoading"
      :mask-closable="false"
      hide-cancel
    >
      <a-alert v-if="suggestWarnings.length" type="warning" show-icon class="mb-3">
        <div class="space-y-1">
          <p v-for="(warning, index) in suggestWarnings" :key="index" class="text-xs">{{ warning }}</p>
        </div>
      </a-alert>
      <a-spin :loading="pricingPreviewLoading" class="block">
        <div class="overflow-hidden rounded border">
          <table class="w-full text-left text-sm">
            <thead class="bg-gray-50 text-gray-500">
              <tr>
                <th class="p-2">{{ t('admin.models.pricingMode.suggestItem') }}</th>
                <th class="p-2">{{ t('admin.models.pricingMode.suggestCurrent') }}</th>
                <th class="p-2">{{ t('admin.models.pricingMode.suggestSuggested') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in suggestRows" :key="row.key" class="border-t">
                <td class="p-2 text-xs">{{ row.label }}</td>
                <td class="p-2 font-mono text-xs text-gray-400">{{ row.current === '—' ? row.current : `¥${row.current}` }}</td>
                <td class="p-2 font-mono text-xs font-medium text-green-600">{{ row.suggested === '—' ? row.suggested : `¥${row.suggested}` }}</td>
              </tr>
              <tr v-if="!suggestRows.length">
                <td class="p-3 text-center text-xs text-gray-400" colspan="3">{{ t('admin.models.pricingMode.suggestEmpty') }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </a-spin>
      <template #footer>
        <div class="flex justify-end gap-2">
          <a-button :disabled="pricingPreviewLoading" @click="cancelPricingSuggest">{{ t('admin.models.pricingMode.cancelBtn') }}</a-button>
          <a-button type="primary" :loading="pricingPreviewLoading" @click="applyPricingSuggest">{{ t('admin.models.pricingMode.applyBtn') }}</a-button>
        </div>
      </template>
    </a-modal>

    <a-modal
      v-model:visible="keyModalVisible"
      :title="keyEditMode ? t('admin.models.actions.edit') : t('admin.models.actions.createKey')"
      :ok-loading="actionLoading"
      :mask-closable="false"
      @before-ok="submitKey"
    >
      <a-form :model="keyForm" layout="vertical">
        <a-form-item :label="t('admin.models.columns.provider')" field="provider">
          <a-select v-model="keyForm.provider" allow-search>
            <a-option v-for="p in providerOptions" :key="p.id" :value="p.name">
              <a-tooltip :content="p.description || t('admin.models.noDescription')" position="tr" mini>
                <div>{{ p.label || p.name }}</div>
              </a-tooltip>
            </a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.models.columns.alias')" field="key_alias">
          <a-input v-model="keyForm.key_alias" :placeholder="t('admin.models.keyModal.placeholders.alias')" />
        </a-form-item>
        <a-form-item :label="t('admin.models.fields.keyValue')" field="key_value">
          <a-input
            v-model="keyForm.key_value"
            :placeholder="keyEditMode ? t('admin.models.keyModal.placeholders.keyValueKeep') : t('admin.models.keyModal.placeholders.keyValue')"
          />
        </a-form-item>
        <a-form-item :label="t('admin.models.columns.tenantQuota')" field="tenant_quota">
          <a-input v-model="keyForm.tenant_quota" :placeholder="t('admin.models.keyModal.placeholders.tenantQuota')" />
          <template #extra>{{ t('admin.models.keyModal.hints.tenantQuota') }}</template>
        </a-form-item>
        <a-form-item :label="t('admin.models.fields.boundModel')" field="model_id">
          <a-select v-model="keyForm.model_id" allow-search allow-clear :placeholder="t('admin.models.keyModal.placeholders.modelId')">
            <a-option value="" :label="t('admin.models.keyModal.options.unlimitedModel')" />
            <a-option v-for="m in modelOnlyList" :key="m.id" :value="m.id" :label="`${m.display_name || m.model_name} (${m.provider})`" />
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.models.fields.effectiveRange')" field="date_range">
          <a-range-picker
            v-model="keyDateRange"
            show-time
            value-format="timestamp"
            :placeholder="[t('admin.models.keyModal.placeholders.effectiveStart'), t('admin.models.keyModal.placeholders.effectiveEnd')]"
          />
        </a-form-item>
      </a-form>
    </a-modal>

    <a-modal
      v-model:visible="tierModalVisible"
      :title="tierEditMode ? t('admin.models.tierModal.title') : '创建档位'"
      :ok-loading="actionLoading"
      :mask-closable="false"
      @before-ok="submitTier"
    >
      <a-form :model="tierForm" layout="vertical">
        <a-form-item label="档位标识" field="tier_code">
          <a-input v-model="tierForm.tier_code" :disabled="tierEditMode" placeholder="如 1, 2, 3" />
        </a-form-item>
        <a-form-item label="档位名称" field="tier_name">
          <a-input v-model="tierForm.tier_name" placeholder="如 经济型、标准型" />
        </a-form-item>
        <a-form-item label="排序序号" field="sort_order">
          <a-input-number v-model="tierForm.sort_order" :min="0" :step="1" />
        </a-form-item>
        <a-form-item label="允许的模型" field="allowed_models">
          <a-select
            v-model="tierForm.allowed_models"
            multiple
            allow-search
            allow-clear
            placeholder="选择允许的模型（留空则不限制）"
          >
            <a-option v-for="m in modelOnlyList" :key="m.id" :value="m.id">
              {{ m.display_name || m.model_name }} ({{ m.provider }})
            </a-option>
          </a-select>
        </a-form-item>
        <a-form-item label="默认模型" field="default_model">
          <a-select
            v-model="tierForm.default_model"
            allow-search
            allow-clear
            placeholder="选择默认模型"
          >
            <a-option v-for="m in modelOnlyList" :key="m.id" :value="m.id">
              {{ m.display_name || m.model_name }} ({{ m.provider }})
            </a-option>
          </a-select>
        </a-form-item>
      </a-form>
    </a-modal>
  </section>
</template>

<style scoped>
.form-group {
  padding: 12px 0;
  border-top: 1px solid #f0f1f3;
}

.form-group-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: #1d2129;
}

.form-group-desc {
  margin: 4px 0 12px;
  font-size: 12px;
  color: #86909c;
  line-height: 1.6;
}

.form-subgroup-title {
  margin: 8px 0;
  font-size: 13px;
  font-weight: 600;
  color: #4e5969;
}

.pricing-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px 12px;
  margin-bottom: 8px;
}

.pricing-grid-2 {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 12px;
  margin-bottom: 8px;
}

.pricing-grid:last-child {
  margin-bottom: 0;
}

.pricing-cell {
  min-width: 0;
}

.pricing-cell-label {
  margin-bottom: 2px;
  font-size: 12px;
  line-height: 18px;
  color: #86909c;
  overflow-wrap: break-word;
  word-break: break-all;
}

@media (max-width: 768px) {
  .pricing-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.models-table th,
.models-table td {
  white-space: nowrap;
}
/* 显示名 / 描述 / 能力标签列允许换行，避免把表格撑得过宽 */
.models-table td:nth-child(3),
.models-table td:nth-child(4),
.models-table td:nth-child(8) {
  white-space: normal;
}
</style>
