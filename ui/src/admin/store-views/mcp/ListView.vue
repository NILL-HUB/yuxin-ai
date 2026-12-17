<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import ResourceCardDescription from '@/shared/components/ResourceCardDescription.vue'
import CardGridSkeleton from '@/admin/components/skeletons/CardGridSkeleton.vue'
import { formatTimestampShort } from '@/shared/utils/time-formatter'
import { getErrorMessage } from '@/shared/utils/error'
import {
  getPublicMcpCategories,
  getPublicMcpProvider,
  getPublicMcpProvidersWithPage,
} from '@/shared/services/mcp'
import { publishAdminMcp, unpublishAdminMcp } from '@/shared/services/admin-mcp'
import { useAdminStore } from '@/shared/stores/admin'
import type { McpCategory, McpProvider } from '@/shared/models/mcp'
import { getStoreCategoryDisplayName, getStoreTypeDisplayName } from '@/admin/utils/store-display'

const props = withDefaults(
  defineProps<{
    hideCreate?: boolean
    adminMode?: boolean
  }>(),
  {
    hideCreate: false,
    adminMode: false,
  },
)

const { t, locale } = useI18n()
const adminStore = useAdminStore()
// 写操作（上架/下架）需 mcp:manage；仅具 mcp:read 的角色只读浏览
const canManage = computed(() => adminStore.hasPermission('mcp:manage'))
const loading = ref(false)
const categories = ref<McpCategory[]>([])
const providers = ref<McpProvider[]>([])
const selectedCategory = ref('all')
const searchWord = ref('')
// 无限滚动分页：与商店技能/应用列表同一模式（此前固定第 1 页，超 50 条不可见）
const page = ref(1)
const pageSize = ref(50)
const hasMore = ref(true)
const showDetailVisible = ref(false)
const detailLoading = ref(false)
const activeProvider = ref<McpProvider | null>(null)

const avatarPalettes = [
  ['#334155', '#0f172a'],
  ['#0369a1', '#1d4ed8'],
  ['#047857', '#0f766e'],
  ['#c2410c', '#d97706'],
  ['#be123c', '#e11d48'],
  ['#0f766e', '#14b8a6'],
]

const hashString = (value: string) => {
  let hash = 0
  for (let i = 0; i < value.length; i += 1) {
    hash = (hash * 33 + value.charCodeAt(i)) >>> 0
  }
  return hash
}

const getAvatarText = (provider: McpProvider) => {
  const source = (provider.label || provider.name || provider.provider_key || 'M').trim()
  const latinParts = source.match(/[A-Za-z0-9]+/g)
  if (latinParts && latinParts.length > 0) {
    return latinParts
      .slice(0, 2)
      .map((item) => item[0]?.toUpperCase())
      .join('')
  }

  const chineseParts = source.match(/[\u4e00-\u9fff]/g)
  if (chineseParts && chineseParts.length > 0) {
    return chineseParts.slice(0, 2).join('')
  }

  return source.slice(0, 2).toUpperCase()
}

const getAvatarStyle = (provider: McpProvider) => {
  const palette = avatarPalettes[hashString(`${provider.provider_key}:${provider.category}:${provider.label}`) % avatarPalettes.length]
  return {
    background: `linear-gradient(135deg, ${palette[0]} 0%, ${palette[1]} 100%)`,
    boxShadow: 'inset 0 1px 0 rgba(255, 255, 255, 0.15)',
  }
}

const categoryNameMap = computed(() => {
  return new Map(categories.value.map((item) => [item.id, item.name]))
})

const getCategoryName = (category: string) => {
  const normalized = String(category || '').trim()
  const mappedName = categoryNameMap.value.get(normalized)
  if (locale.value === 'zh-CN' && mappedName) {
    return mappedName
  }
  return getStoreCategoryDisplayName(normalized, locale.value as 'zh-CN' | 'en-US')
}

const getTypeName = (value: string) => {
  return getStoreTypeDisplayName(value, locale.value as 'zh-CN' | 'en-US')
}

const getCategoryButtonClass = (active: boolean) =>
  [
    'mcp-category-btn',
    active ? 'mcp-category-btn-active' : 'mcp-category-btn-inactive',
  ].join(' ')

const loadCategories = async () => {
  try {
    const res = await getPublicMcpCategories(props.adminMode)
    categories.value = res.data.categories || []
  } catch {
    categories.value = []
  }
}

const loadProviders = async () => {
  if (loading.value) return
  if (!hasMore.value && page.value > 1) return

  loading.value = true
  try {
    const res = await getPublicMcpProvidersWithPage(
      {
        current_page: page.value,
        page_size: pageSize.value,
        search_word: searchWord.value.trim(),
        category: selectedCategory.value === 'all' ? '' : selectedCategory.value,
      },
      props.adminMode,
    )
    const list = res.data.list || []
    if (page.value === 1) {
      providers.value = list
    } else {
      providers.value.push(...list)
    }
    hasMore.value = page.value < (res.data.paginator?.total_page ?? 1)
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('store.mcp.loadFailed')))
  } finally {
    loading.value = false
  }
}

/**
 * 回到第一页重新加载（筛选变化 / 上架动作后调用，避免残留在已滚动的页码上）。
 */
const refreshProviders = async () => {
  page.value = 1
  hasMore.value = true
  await loadProviders()
}

/**
 * 滚动到底自动加载下一页（无限滚动，与商店技能/应用列表同一模式）。
 */
const handleScroll = (event: Event) => {
  const target = event.target as HTMLElement | null
  if (!target) return
  const { scrollTop, scrollHeight, clientHeight } = target
  if (scrollTop + clientHeight >= scrollHeight - 10) {
    if (loading.value || !hasMore.value) return
    page.value += 1
    void loadProviders()
  }
}

const handleSearch = async () => {
  await refreshProviders()
}

const handleCategoryChange = async (category: string) => {
  selectedCategory.value = category
  await refreshProviders()
}

/** 详情加载超时（ms）：远程 MCP 需现场握手（凭证/网络），后端可能长时间 pending。 */
const DETAIL_TIMEOUT_MS = 15000

const loadProviderDetail = async (providerKey: string) => {
  detailLoading.value = true
  showDetailVisible.value = true
  let timedOut = false
  try {
    // Promise.race 兜底超时：不能让抽屉无限转圈（2026-11-24 实测：点 GitHub MCP
    // 详情一直 loading，既无错误也无下一步）。原请求继续在后台完成，不影响后续重试。
    const res = await Promise.race([
      getPublicMcpProvider(providerKey, props.adminMode),
      new Promise<never>((_, reject) => {
        setTimeout(() => {
          timedOut = true
          reject(new Error('detail-timeout'))
        }, DETAIL_TIMEOUT_MS)
      }),
    ])
    activeProvider.value = res.data
  } catch (error: unknown) {
    Message.error(
      timedOut
        ? t('store.mcp.detailTimeout')
        : getErrorMessage(error, t('store.mcp.detailLoadFailed')),
    )
    showDetailVisible.value = false
  } finally {
    detailLoading.value = false
  }
}

const handleCardClick = async (provider: McpProvider) => {
  await loadProviderDetail(provider.provider_key)
}

// UX-3：管理员视角上下架。仅在 store/mcp 公共列表被 admin 页复用时出现（adminMode + mcp:manage）。
const handlePublish = async (provider: McpProvider) => {
  try {
    await publishAdminMcp(provider.id)
    Message.success(t('admin.storeOps.publishSuccess'))
    await refreshProviders()
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('admin.storeOps.publishFailed')))
  }
}

const handleUnpublish = async (provider: McpProvider) => {
  try {
    await unpublishAdminMcp(provider.id)
    Message.success(t('admin.storeOps.unpublishSuccess'))
    await refreshProviders()
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('admin.storeOps.unpublishFailed')))
  }
}

onMounted(async () => {
  await loadCategories()
  await loadProviders()
})
</script>

<template>
  <a-spin :loading="loading" class="block h-full w-full">
    <div class="p-6 flex flex-col h-full min-h-0 overflow-hidden">
      <div class="flex items-center justify-between mb-6 flex-wrap gap-2">
        <div class="flex items-center gap-2">
          <a-avatar :size="32" class="bg-blue-700">
            <icon-computer :size="18" />
          </a-avatar>
          <div>
            <div class="text-lg font-medium text-gray-900">{{ t('store.mcp.title') }}</div>
          </div>
        </div>
      </div>

      <div class="flex items-center justify-between mb-6 flex-wrap gap-2">
        <div class="flex items-center gap-2 flex-wrap">
          <a-button
            type="text"
            :class="getCategoryButtonClass(selectedCategory === 'all')"
            @click="handleCategoryChange('all')"
          >
            {{ t('store.mcp.all') }}
          </a-button>
          <a-button
            v-for="item in categories"
            :key="item.id"
            type="text"
            :class="getCategoryButtonClass(selectedCategory === item.id)"
            @click="handleCategoryChange(item.id)"
          >
            {{ getCategoryName(item.id || item.name) }}
          </a-button>
        </div>

        <a-input-search
          v-model="searchWord"
          :placeholder="t('store.mcp.searchPlaceholder')"
          class="w-full sm:w-[240px] bg-white rounded-lg border-gray-300"
          @search="handleSearch"
        />
      </div>

      <card-grid-skeleton v-if="loading && providers.length === 0" :count="8" />
      <div
        v-else
        class="flex-1 min-h-0 overflow-y-auto overflow-x-hidden scrollbar-thin px-2"
        @scroll="handleScroll"
      >
        <a-row :gutter="[16, 16]">
          <a-col v-for="provider in providers" :key="provider.provider_key" :xs="24" :sm="12" :md="8" :lg="6" :xl="6">
            <a-card
              hoverable
              class="cursor-pointer rounded-lg h-full overflow-hidden"
              :body-style="{ padding: '10px' }"
              @click="handleCardClick(provider)"
            >
              <div class="flex items-start gap-2.5 mb-2">
                <a-avatar
                  :size="34"
                  shape="square"
                  class="shrink-0 overflow-hidden"
                  :style="provider.icon ? { backgroundColor: '#f3f4f6' } : getAvatarStyle(provider)"
                >
                  <img
                    v-if="provider.icon"
                    :src="provider.icon"
                    :alt="provider.name"
                    class="w-full h-full object-cover"
                  />
                  <span v-else class="text-white font-semibold text-[12px] tracking-wide">
                    {{ getAvatarText(provider) }}
                  </span>
                </a-avatar>
                <div class="flex-1 min-w-0">
                <div class="flex items-center gap-1.5 min-w-0">
                  <div class="text-sm font-bold text-gray-900 truncate">{{ provider.label }}</div>
                  <a-tag size="small" color="green">{{ t('store.mcp.bindable') }}</a-tag>
                </div>
                  <div class="text-[11px] text-gray-500 line-clamp-1">
                  {{ t('store.mcp.providerSummary', { name: provider.name, count: provider.tool_count }) }}
                  </div>
                </div>
              </div>

              <resource-card-description :text="provider.description" />

              <div class="flex items-center gap-1.5 flex-wrap mt-2.5">
                <a-tag size="small" color="gray">
                  {{ getCategoryName(provider.category) }}
                </a-tag>
                <a-tag size="small" color="arcoblue">
                  {{ provider.transport }}
                </a-tag>
              </div>

              <div class="flex items-center gap-1.5 mt-2.5">
                <a-avatar :size="16" class="bg-blue-700" :image-url="provider.creator_avatar">
                  {{ (provider.creator_name || 'M')[0] }}
                </a-avatar>
                <div class="text-[11px] text-gray-400">
                  {{ provider.creator_name || t('store.mcp.publicDirectory') }} ·
                  {{ formatTimestampShort(provider.published_at || provider.created_at) }}
                </div>
              </div>

              <div
                v-if="adminMode && canManage"
                class="flex items-center justify-end gap-1.5 mt-2.5 pt-2 border-t border-gray-100 flex-wrap"
                @click.stop
              >
                <a-button
                  v-if="!provider.is_public"
                  size="mini"
                  type="outline"
                  :data-testid="`store-mcp-publish-${provider.provider_key}`"
                  @click="handlePublish(provider)"
                >
                  {{ t('admin.storeOps.actions.publish') }}
                </a-button>
                <a-button
                  v-else
                  size="mini"
                  type="outline"
                  status="warning"
                  :data-testid="`store-mcp-unpublish-${provider.provider_key}`"
                  @click="handleUnpublish(provider)"
                >
                  {{ t('admin.storeOps.actions.unpublish') }}
                </a-button>
              </div>
            </a-card>
          </a-col>

          <a-col v-if="providers.length === 0" :span="24">
            <a-empty :description="t('store.mcp.empty')" class="py-20" />
          </a-col>
        </a-row>
      </div>
    </div>

    <a-drawer
      :visible="showDetailVisible"
      :width="560"
      :footer="false"
      :title="t('store.mcp.detailTitle')"
      :drawer-style="{ background: '#F9FAFB' }"
      @cancel="showDetailVisible = false"
    >
      <a-spin :loading="detailLoading" class="block h-full w-full">
        <div v-if="activeProvider" class="flex flex-col gap-4">
          <div class="flex items-start gap-3">
            <a-avatar
              :size="40"
              shape="square"
              class="overflow-hidden"
              :style="activeProvider.icon ? { backgroundColor: '#f3f4f6' } : getAvatarStyle(activeProvider)"
            >
              <img
                v-if="activeProvider.icon"
                :src="activeProvider.icon"
                :alt="activeProvider.name"
                class="w-full h-full object-cover"
              />
              <span v-else class="text-white font-semibold text-[12px] tracking-wide">
                {{ getAvatarText(activeProvider) }}
              </span>
            </a-avatar>
            <div class="flex-1 min-w-0">
            <div class="flex items-center gap-2 flex-wrap">
              <div class="text-sm font-bold text-gray-900">{{ activeProvider.label }}</div>
              <a-tag size="small" color="green">{{ t('store.mcp.bindable') }}</a-tag>
            </div>
              <div class="text-[11px] text-gray-500 mt-1">
                {{ activeProvider.creator_name || t('store.mcp.publicDirectory') }} · {{ t('store.mcp.publicSource') }}
              </div>
            </div>
          </div>

          <div class="rounded-lg bg-white p-3.5">
            <div class="text-sm text-gray-600 whitespace-pre-wrap">
              {{ activeProvider.description }}
            </div>
          </div>

          <div class="grid grid-cols-2 gap-3">
            <div class="rounded-lg bg-white p-3">
              <div class="text-xs text-gray-500 mb-1">{{ t('store.mcp.transport') }}</div>
              <div class="text-sm text-gray-800">{{ activeProvider.transport }}</div>
            </div>
            <div class="rounded-lg bg-white p-3">
              <div class="text-xs text-gray-500 mb-1">{{ t('store.mcp.toolCountLabel') }}</div>
              <div class="text-sm text-gray-800">{{ activeProvider.tool_count }}</div>
            </div>
            <div class="rounded-lg bg-white p-3">
              <div class="text-xs text-gray-500 mb-1">{{ t('store.mcp.source') }}</div>
              <div class="text-sm text-gray-800 break-all">{{ t('store.mcp.publicSource') }}</div>
            </div>
            <div class="rounded-lg bg-white p-3">
              <div class="text-xs text-gray-500 mb-1">{{ t('store.mcp.category') }}</div>
              <a-tag size="small" color="gray">{{ getCategoryName(activeProvider.category) }}</a-tag>
            </div>
          </div>

          <div v-if="activeProvider.bind_reason" class="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
            {{ activeProvider.bind_reason }}
          </div>

          <div>
            <div class="flex items-center gap-2 mb-3">
              <div class="text-sm font-semibold text-gray-800">{{ t('store.mcp.toolsTitle') }}</div>
              <a-tag size="small">{{ t('store.mcp.toolCount', { count: activeProvider.tools.length }) }}</a-tag>
            </div>

            <div v-if="activeProvider.tools.length > 0" class="flex flex-col gap-2">
              <a-card
                v-for="tool in activeProvider.tools"
                :key="tool.name"
                class="rounded-lg"
                :body-style="{ padding: '12px' }"
              >
                <div class="font-semibold text-gray-900 mb-1">{{ tool.label }}</div>
                <div class="text-xs text-gray-500">{{ tool.description || t('store.mcp.noDescription') }}</div>
                <div v-if="tool.inputs.length > 0" class="mt-3">
                  <div class="text-xs text-gray-500 mb-2">{{ t('store.mcp.parameters') }}</div>
                  <div class="flex flex-col gap-2">
                    <div v-for="input in tool.inputs" :key="input.name" class="rounded-md bg-gray-50 p-2">
                      <div class="flex items-center gap-2 text-xs">
                        <div class="font-semibold text-gray-800">{{ input.name }}</div>
                        <div class="text-gray-500">{{ getTypeName(input.type) }}</div>
                        <a-tag v-if="input.required" size="small" color="red">{{ t('store.mcp.required') }}</a-tag>
                      </div>
                      <div class="text-xs text-gray-500 mt-1">{{ input.description }}</div>
                    </div>
                  </div>
                </div>
              </a-card>
            </div>

            <a-empty v-else :description="t('store.mcp.noTools')" />
          </div>
        </div>
      </a-spin>
    </a-drawer>
  </a-spin>
</template>

<style scoped>
.scrollbar-hide {
  scrollbar-width: none;
  -ms-overflow-style: none;
}

.scrollbar-hide::-webkit-scrollbar {
  display: none;
}

.line-clamp-1 {
  display: -webkit-box;
  -webkit-line-clamp: 1;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.mcp-category-btn {
  height: 32px;
  border-radius: 10px;
  padding: 0 12px;
  font-size: 12px;
}

.mcp-category-btn-active {
  background: #eef2f7 !important;
  color: #111827 !important;
}

.mcp-category-btn-inactive {
  color: #4b5563 !important;
}

.mcp-category-btn:hover {
  background: #f3f4f6 !important;
}

.mcp-category-btn-active:hover {
  background: #e5e7eb !important;
}
</style>
