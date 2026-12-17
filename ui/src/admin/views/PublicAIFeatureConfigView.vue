<script setup lang="ts">
import { onMounted, ref, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import {
  listPublicAIFeatures,
  updatePublicAIFeature,
  listAvailableModels,
  previewBatchBind,
  batchBind,
  type PublicAIFeature,
  type AvailableModel,
  type BatchBindResult,
} from '@/admin/services/admin-public-ai-feature'
import { getErrorMessage } from '@/shared/utils/error'
import AdminGroupedShell from '@/admin/components/AdminGroupedShell.vue'
import AppButton from '@/shared/components/AppButton.vue'
import AppTag from '@/shared/components/AppTag.vue'

const { t } = useI18n()

const loading = ref(false)
const features = ref<PublicAIFeature[]>([])
// allModels: 列表展示用的全量模型（用于 getModelLabel 显示友好名称）
// editModels: 编辑弹层下拉框用的按 model_type 过滤的模型
const allModels = ref<AvailableModel[]>([])
const editModels = ref<AvailableModel[]>([])
const editingKey = ref<string | null>(null)
const editingFeature = ref<PublicAIFeature | null>(null)
const saving = ref(false)
const editForm = ref({
  model_config_id: '',
  enabled: true,
  fallback_tier: '1',
  billable: false,
})

// 2026-11-26 重设计：几十个 feature 一列堆叠「找一个要滑很久」。改用左侧分类
// 导航 + 搜索（复用 AdminGroupedShell），默认「全部」两列网格。
const activeCategory = ref('all')
const featureQuery = ref('')
const featureSearching = computed(() => featureQuery.value.trim().length > 0)

const featureGroups = computed(() => {
  const counts = new Map<string, number>()
  for (const feature of features.value) {
    const key = feature.feature_category || 'general'
    counts.set(key, (counts.get(key) || 0) + 1)
  }
  const groups = [
    { key: 'all', label: t('admin.publicAIFeature.categories.all'), count: features.value.length },
  ]
  for (const category of categories.value) {
    if (!category.value) continue
    const count = counts.get(category.value) || 0
    if (count > 0) {
      groups.push({ key: category.value, label: category.label, count })
    }
  }
  return groups
})

const featureSearchResults = computed(() => {
  const query = featureQuery.value.trim().toLowerCase()
  if (!query) return []
  return features.value
    .filter((feature) => {
      const haystack = [
        feature.feature_name,
        feature.feature_key,
        feature.feature_description || '',
        categoryLabel(feature.feature_category),
      ]
        .join(' ')
        .toLowerCase()
      return haystack.includes(query)
    })
    .map((feature) => ({ key: feature.feature_key, label: feature.feature_name }))
})

const visibleFeatures = computed(() => {
  const query = featureQuery.value.trim().toLowerCase()
  if (query) {
    const hits = new Set(featureSearchResults.value.map((item) => item.key))
    return features.value.filter((feature) => hits.has(feature.feature_key))
  }
  if (activeCategory.value === 'all') return features.value
  return features.value.filter((feature) => feature.feature_category === activeCategory.value)
})

const categories = computed(() => [
  { value: '', label: t('admin.publicAIFeature.categories.all') },
  { value: 'icon', label: t('admin.publicAIFeature.categories.icon') },
  { value: 'memory', label: t('admin.publicAIFeature.categories.memory') },
  { value: 'routing', label: t('admin.publicAIFeature.categories.routing') },
  { value: 'assistant', label: t('admin.publicAIFeature.categories.assistant') },
  { value: 'conversation', label: t('admin.publicAIFeature.categories.conversation') },
  { value: 'chat', label: t('admin.publicAIFeature.categories.chat') },
  { value: 'generation', label: t('admin.publicAIFeature.categories.generation') },
  { value: 'general', label: t('admin.publicAIFeature.categories.general') },
])

// 档位口径与模型池一致：数字 0-5（后端已把历史 cheap/standard/strong 迁移为数字）。
// 语义标签走 i18n（tier0..tier5），不在页面里写死文案。
const TIER_VALUES = ['0', '1', '2', '3', '4', '5']
const LEGACY_TIER_VALUES: Record<string, string> = {
  cheap: '1',
  standard: '2',
  strong: '3',
  premium: '3',
  vision: '4',
  long_context: '5',
}
const fallbackTiers = computed(() => TIER_VALUES.map(value => ({
  value,
  label: t(`admin.publicAIFeature.tiers.tier${value}`),
})))

function normalizeTier(value: string): string {
  const normalized = String(value || '').trim().toLowerCase()
  return LEGACY_TIER_VALUES[normalized] || normalized
}

function getModelLabel(modelId: string | null): string {
  if (!modelId) return ''
  const m = allModels.value.find(m => m.id === modelId)
  return m ? m.label : modelId
}

function formatLastCalled(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (isNaN(d.getTime())) return iso
  // 相对时间：今天显示 HH:mm，昨天显示"昨天 HH:mm"，更早显示 YYYY-MM-DD HH:mm
  const now = new Date()
  const sameYear = d.getFullYear() === now.getFullYear()
  const sameMonth = d.getMonth() === now.getMonth()
  const pad = (n: number) => n.toString().padStart(2, '0')
  const hh = pad(d.getHours())
  const mm = pad(d.getMinutes())
  if (sameYear && sameMonth) {
    const dayDiff = now.getDate() - d.getDate()
    if (dayDiff === 0) return `${hh}:${mm}`
    if (dayDiff === 1) return `昨天 ${hh}:${mm}`
  }
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hh}:${mm}`
}

async function loadFeatures() {
  loading.value = true
  try {
    const res = await listPublicAIFeatures()
    features.value = res.items
  } catch (e) {
    Message.error(getErrorMessage(e, t('common.loadFailed')))
  } finally {
    loading.value = false
  }
}

async function loadAllModels() {
  try {
    const res = await listAvailableModels()
    allModels.value = res.items
  } catch (e) {
    Message.error(getErrorMessage(e, t('common.loadFailed')))
  }
}

async function loadEditModels(modelType?: string) {
  try {
    const res = await listAvailableModels(modelType)
    editModels.value = res.items
  } catch (e) {
    Message.error(getErrorMessage(e, t('common.loadFailed')))
  }
}

function startEdit(feature: PublicAIFeature) {
  editingFeature.value = feature
  editingKey.value = feature.feature_key
  editForm.value = {
    model_config_id: feature.model_config_id || '',
    enabled: feature.enabled,
    fallback_tier: TIER_VALUES.includes(normalizeTier(feature.fallback_tier))
      ? normalizeTier(feature.fallback_tier)
      : '2',
    billable: feature.billable,
  }
  // 按功能的 model_type 加载对应类型的可选模型，防止误选不匹配的类型
  loadEditModels(feature.model_type)
}

async function saveFeature() {
  if (!editingKey.value) return
  saving.value = true
  try {
    await updatePublicAIFeature(editingKey.value, {
      model_config_id: editForm.value.model_config_id || undefined,
      enabled: editForm.value.enabled,
      fallback_tier: editForm.value.fallback_tier,
      billable: editForm.value.billable,
    })
    Message.success(t('common.saveSuccess'))
    editingFeature.value = null
    editingKey.value = null
    await loadFeatures()
  } catch (e) {
    Message.error(getErrorMessage(e, t('common.saveFailed')))
  } finally {
    saving.value = false
  }
}

function cancelEdit() {
  editingFeature.value = null
  editingKey.value = null
}

// ---------------------------------------------------------------------------
// 一键配置：按模型类型批量绑定目标模型（受影响功能清单预览后执行）
// ---------------------------------------------------------------------------
// 可选的批量配置目标类型：预置功能以 chat/image_generation 为主，
// 额外提供别名族（image/embedding/rerank/audio）供模型池兼容。
const BATCH_TYPE_OPTIONS = [
  'chat',
  'image_generation',
  'image',
  'embedding',
  'rerank',
  'audio',
]

const batchModalVisible = ref(false)
const batchSubmitting = ref(false)
const batchPreview = ref<BatchBindResult | null>(null)
const batchPreviewing = ref(false)
const batchForm = ref({
  model_type: 'chat',
  model_config_id: '',
  fallback_tier: 'cheap',
})
// 弹层内目标模型下拉的可选列表（按所选 model_type 过滤，来自模型池）
const batchModels = ref<AvailableModel[]>([])

function categoryLabel(category: string): string {
  const key = `admin.publicAIFeature.categories.${category}`
  const label = t(key)
  // 未知/新增分类：显示原值，绝不把裸 i18n key 交给用户
  return label === key ? (category || '-') : label
}

function modelTypeLabel(type: string): string {
  const key = `admin.publicAIFeature.modelTypes.${type}`
  const label = t(key)
  return label === key ? type : label
}

function tierLabel(tier: string): string {
  const normalized = normalizeTier(tier)
  const key = `admin.publicAIFeature.tiers.tier${normalized}`
  const label = t(key)
  // 未知/自定义档位：显示原值（不能把裸 i18n key 交给用户）
  return label === key ? (tier || '-') : label
}

function openBatchModal() {
  batchModalVisible.value = true
  batchPreview.value = null
  batchForm.value = { model_type: 'chat', model_config_id: '', fallback_tier: '1' }
  batchModels.value = []
  // 默认加载 chat 类型可选模型
  loadBatchModels('chat')
}

async function loadBatchModels(modelType: string) {
  try {
    const res = await listAvailableModels(modelType || undefined)
    batchModels.value = res.items
  } catch (e) {
    Message.error(getErrorMessage(e, t('common.loadFailed')))
  }
}

async function handleBatchTypeChange(type: string) {
  batchForm.value.model_config_id = ''
  batchPreview.value = null
  await loadBatchModels(type)
}

async function handleBatchModelChange() {
  batchPreview.value = null
}

async function loadBatchPreview() {
  if (!batchForm.value.model_config_id) {
    Message.warning(t('admin.publicAIFeature.batchModelRequired'))
    return
  }
  batchPreviewing.value = true
  try {
    batchPreview.value = await previewBatchBind({
      model_type: batchForm.value.model_type,
      model_config_id: batchForm.value.model_config_id,
    })
  } catch (e) {
    Message.error(getErrorMessage(e, t('admin.publicAIFeature.batchPreviewFailed')))
  } finally {
    batchPreviewing.value = false
  }
}

async function confirmBatchBind() {
  if (!batchForm.value.model_config_id) {
    Message.warning(t('admin.publicAIFeature.batchModelRequired'))
    return
  }
  batchSubmitting.value = true
  try {
    const result = await batchBind({
      model_type: batchForm.value.model_type,
      model_config_id: batchForm.value.model_config_id,
      fallback_tier: batchForm.value.fallback_tier,
    })
    batchModalVisible.value = false
    batchPreview.value = null
    Message.success(t('admin.publicAIFeature.batchSuccess', { count: result.updated }))
    await loadFeatures()
  } catch (e) {
    Message.error(getErrorMessage(e, t('admin.publicAIFeature.batchFailed')))
  } finally {
    batchSubmitting.value = false
  }
}

onMounted(() => {
  loadFeatures()
  loadAllModels()
})
</script>

<template>
  <AdminGroupedShell
    :groups="featureGroups"
    :active-key="activeCategory"
    v-model:search-query="featureQuery"
    :searching="featureSearching"
    :results="featureSearchResults"
    :search-placeholder="t('admin.publicAIFeature.nav.searchPlaceholder')"
    :searching-text="
      t('admin.publicAIFeature.nav.searching', { count: featureSearchResults.length })
    "
    :no-results-text="t('admin.publicAIFeature.nav.noResults')"
    @select="activeCategory = $event"
  >
    <template #title>
      <p class="page-kicker">Public AI</p>
      <h2>{{ t('admin.publicAIFeature.title') }}</h2>
    </template>
    <template #actions>
      <AppButton variant="primary" size="small" @click="openBatchModal">
        {{ t('admin.publicAIFeature.batchBindBtn') }}
      </AppButton>
    </template>

    <p class="page-desc">{{ t('admin.publicAIFeature.description') }}</p>

    <div v-if="loading" class="feature-loading">{{ t('common.loading') }}</div>

    <div v-else class="feature-grid">
      <article v-for="feature in visibleFeatures" :key="feature.feature_key" class="feature-card">
        <header class="feature-head">
          <div class="feature-title">
            <span class="feature-name">{{ feature.feature_name }}</span>
            <AppTag size="small" variant="neutral">{{ categoryLabel(feature.feature_category) }}</AppTag>
            <AppTag size="small" variant="info">{{ modelTypeLabel(feature.model_type) }}</AppTag>
            <AppTag size="small" :variant="feature.billable ? 'warning' : 'neutral'">
              {{
                feature.billable
                  ? t('admin.publicAIFeature.billable')
                  : t('admin.publicAIFeature.systemBorne')
              }}
            </AppTag>
            <AppTag size="small" :variant="feature.enabled ? 'success' : 'danger'">
              {{ feature.enabled ? t('common.enabled') : t('common.disabled') }}
            </AppTag>
          </div>
          <AppButton variant="text" size="mini" @click="startEdit(feature)">
            {{ t('common.edit') }}
          </AppButton>
        </header>

        <p v-if="feature.feature_description" class="feature-desc">
          {{ feature.feature_description }}
        </p>

        <div class="feature-meta">
          <span class="feature-key">{{ feature.feature_key }}</span>
          <span>
            {{ t('admin.publicAIFeature.boundModel') }}：
            <strong v-if="feature.model_config_id">{{ getModelLabel(feature.model_config_id) }}</strong>
            <span v-else class="is-muted">
              {{ t('admin.publicAIFeature.unbound') }}（{{ t('admin.publicAIFeature.useFallback') }}:
              {{ tierLabel(feature.fallback_tier) }}）
            </span>
          </span>
          <span class="is-muted">
            {{ t('admin.publicAIFeature.lastCalledAt') }}：
            {{
              feature.last_called_at
                ? formatLastCalled(feature.last_called_at)
                : t('admin.publicAIFeature.neverCalled')
            }}
          </span>
        </div>
      </article>
    </div>

<!-- 编辑弹层 -->
    <div v-if="editingKey" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50" @click.self="cancelEdit">
      <div class="modal-panel w-[480px] max-w-[calc(100vw-32px)] max-h-[85vh] overflow-y-auto">
        <h2 class="text-xl font-bold mb-4">{{ t('admin.publicAIFeature.edit') }}</h2>
        <div class="space-y-4">
          <!-- 绑定模型下拉框 -->
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('admin.publicAIFeature.boundModel') }}</label>
            <div class="text-xs text-[var(--aicss-muted)] mb-2">
              {{ t('admin.publicAIFeature.modelTypeLabel') }}:
              <span class="font-medium">{{ modelTypeLabel(editingFeature?.model_type || 'chat') }}</span>
            </div>
            <select v-model="editForm.model_config_id" class="w-full border rounded px-3 py-2">
              <option value="">{{ t('admin.publicAIFeature.unbound') }}（{{ t('admin.publicAIFeature.useFallback') }}）</option>
              <option v-for="m in editModels" :key="m.id" :value="m.id">{{ m.label }}</option>
            </select>
            <p class="text-xs text-[var(--aicss-muted)] mt-1">{{ t('admin.publicAIFeature.boundModelHint') }}</p>
          </div>
          <!-- 降级档位 -->
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('admin.publicAIFeature.fallbackTier') }}</label>
            <select v-model="editForm.fallback_tier" class="w-full border rounded px-3 py-2">
              <option v-for="tier in fallbackTiers" :key="tier.value" :value="tier.value">{{ tier.label }}</option>
            </select>
            <p class="text-xs text-[var(--aicss-muted)] mt-1">{{ t('admin.publicAIFeature.fallbackTierHint') }}</p>
          </div>
          <!-- 计费模式：系统承担 / 扣用户额度 -->
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('admin.publicAIFeature.billingMode') }}</label>
            <div class="flex gap-3">
              <label class="flex-1 flex items-center gap-2 border rounded px-3 py-2 cursor-pointer transition-colors"
                     :class="editForm.billable ? 'border-gray-200 bg-[var(--aicss-surface)]' : 'border-blue-400 bg-blue-50'">
                <input type="radio" :value="false" v-model="editForm.billable" />
                <span class="text-sm">{{ t('admin.publicAIFeature.systemBorne') }}</span>
              </label>
              <label class="flex-1 flex items-center gap-2 border rounded px-3 py-2 cursor-pointer transition-colors"
                     :class="editForm.billable ? 'border-amber-400 bg-[color-mix(in_srgb,var(--aicss-accent)_10%,transparent)]' : 'border-gray-200 bg-[var(--aicss-surface)]'">
                <input type="radio" :value="true" v-model="editForm.billable" />
                <span class="text-sm">{{ t('admin.publicAIFeature.billable') }}</span>
              </label>
            </div>
            <p class="text-xs text-[var(--aicss-muted)] mt-1">{{ t('admin.publicAIFeature.billingModeHint') }}</p>
          </div>
          <!-- 开关 -->
          <div>
            <label class="flex items-center gap-2">
              <input type="checkbox" v-model="editForm.enabled" />
              <span class="text-sm font-medium">{{ t('common.enabled') }}</span>
            </label>
            <p class="text-xs text-[var(--aicss-muted)] mt-1">{{ t('admin.publicAIFeature.enabledHint') }}</p>
          </div>
        </div>
        <div class="flex justify-end gap-3 mt-6">
          <button class="px-4 py-2 border rounded hover:bg-[var(--aicss-surface-2,var(--aicss-surface))]" @click="cancelEdit">{{ t('common.cancel') }}</button>
          <button class="px-4 py-2 bg-blue-600 text-white rounded hover:bg-blue-700 disabled:opacity-50"
                  :disabled="saving" @click="saveFeature">
            {{ saving ? t('common.saving') : t('common.save') }}
          </button>
        </div>
      </div>
    </div>

    <!-- 一键配置弹层：按模型类型批量绑定目标模型 -->
    <div v-if="batchModalVisible" class="fixed inset-0 bg-black/40 flex items-center justify-center z-50" @click.self="batchModalVisible = false">
      <div class="modal-panel w-[620px] max-w-[calc(100vw-32px)] max-h-[85vh] overflow-y-auto">
        <h2 class="text-xl font-bold mb-1">{{ t('admin.publicAIFeature.batchBindBtn') }}</h2>
        <p class="text-sm text-[var(--aicss-muted)] mb-4">{{ t('admin.publicAIFeature.batchBindDesc') }}</p>

        <div class="space-y-4">
          <!-- 模型类型 -->
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('admin.publicAIFeature.modelTypeLabel') }}</label>
            <select
              v-model="batchForm.model_type"
              class="w-full border rounded px-3 py-2"
              @change="handleBatchTypeChange(batchForm.model_type)"
            >
              <option v-for="type in BATCH_TYPE_OPTIONS" :key="type" :value="type">{{ modelTypeLabel(type) }}</option>
            </select>
            <p class="text-xs text-[var(--aicss-muted)] mt-1">{{ t('admin.publicAIFeature.batchTypeHint') }}</p>
          </div>
          <!-- 目标模型（模型池按类型过滤） -->
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('admin.publicAIFeature.batchTargetModel') }}</label>
            <select
              v-model="batchForm.model_config_id"
              class="w-full border rounded px-3 py-2"
              @change="handleBatchModelChange"
            >
              <option value="">{{ t('admin.publicAIFeature.batchModelPlaceholder') }}</option>
              <option v-for="m in batchModels" :key="m.id" :value="m.id">{{ m.label }}</option>
            </select>
            <div class="flex items-center gap-2 mt-2">
              <button
                class="px-3 py-1.5 text-sm border border-blue-600 text-[var(--aicss-accent)] rounded hover:bg-blue-50 disabled:opacity-50"
                :disabled="batchPreviewing || !batchForm.model_config_id"
                @click="loadBatchPreview"
              >
                {{ batchPreviewing ? t('admin.publicAIFeature.batchPreviewing') : t('admin.publicAIFeature.batchPreviewBtn') }}
              </button>
            </div>
          </div>
          <!-- 回退档位（可选一并调整） -->
          <div>
            <label class="block text-sm font-medium mb-1">{{ t('admin.publicAIFeature.fallbackTier') }}</label>
            <select v-model="batchForm.fallback_tier" class="w-full border rounded px-3 py-2">
              <option v-for="tier in fallbackTiers" :key="tier.value" :value="tier.value">{{ tier.label }}</option>
            </select>
            <p class="text-xs text-[var(--aicss-muted)] mt-1">{{ t('admin.publicAIFeature.batchTierHint') }}</p>
          </div>

          <!-- 受影响功能清单预览 -->
          <div v-if="batchPreview" class="border rounded-lg bg-[var(--aicss-surface-2,var(--aicss-surface))] p-3">
            <div class="flex items-center justify-between mb-2">
              <span class="text-sm font-medium">{{ t('admin.publicAIFeature.batchAffectedTitle', { count: batchPreview.items.length }) }}</span>
              <span v-if="batchPreview.skipped > 0" class="text-xs text-[var(--aicss-muted)]">
                {{ t('admin.publicAIFeature.batchSkipped', { count: batchPreview.skipped }) }}
              </span>
            </div>
            <div class="max-h-48 overflow-y-auto border rounded bg-[var(--aicss-surface)]">
              <table class="w-full text-xs">
                <thead class="bg-[var(--aicss-surface-2,var(--aicss-surface))] sticky top-0">
                  <tr>
                    <th class="text-left px-2 py-1.5 font-medium text-[var(--aicss-muted)]">{{ t('admin.publicAIFeature.columns.name') }}</th>
                    <th class="text-left px-2 py-1.5 font-medium text-[var(--aicss-muted)]">{{ t('admin.publicAIFeature.featureKeyLabel') }}</th>
                    <th class="text-left px-2 py-1.5 font-medium text-[var(--aicss-muted)]">{{ t('admin.publicAIFeature.fallbackTier') }}</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="item in batchPreview.items" :key="item.feature_key" class="border-t border-gray-100">
                    <td class="px-2 py-1.5">{{ item.feature_name }}</td>
                    <td class="px-2 py-1.5 font-mono text-[var(--aicss-muted)]">{{ item.feature_key }}</td>
                    <td class="px-2 py-1.5">{{ tierLabel(item.fallback_tier) }}</td>
                  </tr>
                  <tr v-if="batchPreview.items.length === 0">
                    <td colspan="3" class="px-2 py-3 text-center text-[var(--aicss-muted)]">{{ t('admin.publicAIFeature.batchNoAffected') }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-if="batchPreview.model" class="text-xs text-[var(--aicss-muted)] mt-2">
              {{ t('admin.publicAIFeature.batchTargetSummary', { model: batchPreview.model.provider + ' / ' + batchPreview.model.model_name }) }}
            </p>
          </div>
        </div>

        <div class="flex justify-end gap-3 mt-6">
          <button class="px-4 py-2 border rounded hover:bg-[var(--aicss-surface-2,var(--aicss-surface))]" @click="batchModalVisible = false">{{ t('common.cancel') }}</button>
          <button
            class="px-4 py-2 bg-blue-600 text-white rounded hover:bg-blue-700 disabled:opacity-50"
            :disabled="batchSubmitting || !batchForm.model_config_id"
            @click="confirmBatchBind"
          >
            {{ batchSubmitting ? t('common.saving') : t('admin.publicAIFeature.batchBindBtn') }}
          </button>
        </div>
      </div>
    </div>
  </AdminGroupedShell>
</template>

<style scoped>

.page-kicker {
  margin: 0;
  color: var(--aicss-muted);
  font-size: 11px;
  letter-spacing: 0.14em;
  text-transform: uppercase;
}

h2 {
  margin: 0;
  color: var(--aicss-text);
  font-size: 16px;
}

.page-desc {
  margin: 0;
  color: var(--aicss-muted);
  font-size: 12.5px;
}

.feature-loading {
  padding: 32px;
  color: var(--aicss-muted);
  font-size: 13px;
  text-align: center;
}

.feature-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(380px, 1fr));
  gap: 12px;
}

.feature-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 14px;
  border: 1px solid var(--aicss-border);
  border-radius: 14px;
  background: var(--aicss-surface);
}

.feature-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.feature-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.feature-name {
  color: var(--aicss-text);
  font-size: 14px;
  font-weight: 600;
}

.feature-desc {
  margin: 0;
  color: var(--aicss-muted);
  font-size: 12px;
  line-height: 1.65;
}

.feature-meta {
  display: flex;
  flex-direction: column;
  gap: 3px;
  color: var(--aicss-text);
  font-size: 12px;
}

.feature-key {
  color: var(--aicss-muted);
  font-family: var(--aicss-font-mono, ui-monospace, SFMono-Regular, monospace);
  font-size: 11px;
}

.feature-meta .is-muted {
  color: var(--aicss-muted);
}

.modal-panel {
  border: 1px solid var(--aicss-border);
  border-radius: 14px;
  background: var(--aicss-surface);
  color: var(--aicss-text);
  padding: 20px;
}
</style>
