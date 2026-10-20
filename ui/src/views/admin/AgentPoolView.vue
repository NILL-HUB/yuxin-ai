<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message, Modal } from '@arco-design/web-vue'
import {
  checkAgentHealth,
  createAgentPoolConfig,
  deleteAgentPoolConfig,
  getAgentPoolStats,
  listAgentPoolConfigs,
  setAgentPoolStatus,
  updateAgentPoolConfig,
} from '@/services/admin-agent-pool'
import { listAdminApps, updateAdminAppMetadata, type AdminAppRecord } from '@/services/admin-apps'
import type { AgentMetadata } from '@/models/app'
import { getErrorMessage } from '@/utils/error'
import GovernanceModeBanner from '@/components/GovernanceModeBanner.vue'
import { useAdminStore } from '@/stores/admin'
import { getAgentAvatarStyle, getAgentAvatarText } from '@/utils/admin-agent-display'
import AppPagination from '@/components/AppPagination.vue'
import { paginationFromState, usePagination } from '@/hooks/use-pagination'

const { t } = useI18n()
const adminStore = useAdminStore()

// 写操作需 agent_pool:manage；仅具 agent_pool:read 的角色（如 viewer）只读浏览
const canManage = computed(() => adminStore.hasPermission('agent_pool:manage'))

// ==================== 类型定义 ====================

type AgentPoolConfig = {
  id: string
  app_id: string
  enabled: boolean
  health_status: string
  last_health_check_at?: number
  metadata?: Record<string, unknown>
  preset_prompt_summary?: string
  created_at?: number
  updated_at?: number
}

type PoolStatsItem = {
  total: number
  enabled: number
  healthy: number
}

type AppOption = {
  value: string
  label: string
  name: string
}

// ==================== 常量定义 ====================

const COST_LEVELS = ['low', 'medium', 'high']

// 路由治理字段枚举（与后端 App.agent_metadata 的 risk_level / primary_pool 对齐）。
// 注意 risk_level 枚举报 safe/medium/high（agent_entity.AgentRiskLevel），与池配置的 cost 档位不同。
const RISK_LEVEL_OPTIONS = ['safe', 'medium', 'high'] as const
// 内置主池（来自后端 BUILTIN_AGENT_SUB_POOLS），用于 primary_pool 下拉
const PRIMARY_POOL_OPTIONS = [
  'general',
  'coding',
  'office',
  'data',
  'research',
  'customer_service',
  'internal_admin',
] as const
// 默认路由治理字段：risk_level 必须与 AgentMetadata['risk_level'] 一致（提交时写入 App.agent_metadata）
const DEFAULT_ROUTE_FIELDS: {
  primary_pool: string
  risk_level: AgentMetadata['risk_level']
  routing_priority: number
} = { primary_pool: 'general', risk_level: 'safe', routing_priority: 50 }

// ==================== 标签 & 颜色映射 ====================

const costLabel = (cost: string) => t(`admin.agentPool.costLabels.${cost}`)
const healthLabel = (status: string) => t(`admin.agentPool.healthLabels.${status}`)
// 主池 / 风险等级标签：直接读 agentPool 板块枚举文案
const poolLabel = (pool: string) => t(`admin.agentPool.poolLabels.${pool}`)
const routeRiskLabel = (risk: string) => t(`admin.agentPool.routeRiskLabels.${risk}`)

const healthColor = (status: string) =>
  ({ healthy: 'green', degraded: 'orange', offline: 'red', unknown: 'gray' } as Record<string, string>)[status] || 'gray'

const costColor = (cost: string) =>
  ({ low: 'green', medium: 'orange', high: 'red' } as Record<string, string>)[cost] || 'gray'

// 从 metadata 中提取 cost_level
const getCostLevel = (config: AgentPoolConfig) => {
  const metadata = config.metadata || {}
  return (metadata.cost_level as string) || 'medium'
}

// 从 metadata 中提取 capabilities
const getCapabilities = (config: AgentPoolConfig) => {
  const metadata = config.metadata || {}
  return (metadata.capabilities as string[]) || []
}

// ==================== Agent 池配置状态 ====================

const loading = ref(false)
const actionLoading = ref(false)
const configs = ref<AgentPoolConfig[]>([])
const stats = ref<PoolStatsItem[]>([])
const apps = ref<AdminAppRecord[]>([])
const appSearchLoading = ref(false)

const filters = ref({
  current_page: 1,
  page_size: 20,
})
const total = ref(0)

// App 选项：将已加载的 App 转为下拉选项
const appOptions = computed<AppOption[]>(() =>
  apps.value.map((app) => ({
    value: app.id,
    label: app.name || app.id,
    name: app.name || app.id,
  })),
)

// 根据 app_id 获取 App 名称，未命中时回退为截断的 UUID
const getAppLabel = (appId: string) => {
  const app = apps.value.find((a) => a.id === appId)
  return app?.name || `${appId.substring(0, 8)}...`
}

// 远程搜索 App，用于 a-select 的 @search 事件
const searchApps = async (keyword: string) => {
  appSearchLoading.value = true
  try {
    const data = await listAdminApps({
      current_page: 1,
      page_size: 50,
      search: keyword || undefined,
    })
    apps.value = data.list || []
  } catch {
    // 搜索失败时保留已有列表，不打断用户操作
  } finally {
    appSearchLoading.value = false
  }
}

const modalVisible = ref(false)
const editMode = ref(false)
const editingId = ref('')
const form = ref({
  app_id: '',
  enabled: true,
  cost_level: 'medium',
  capabilities: [] as string[],
  task_types: [] as string[],
  // 路由治理字段：由 App.agent_metadata 承载，提交时经 updateAdminAppMetadata 持久化
  primary_pool: DEFAULT_ROUTE_FIELDS.primary_pool,
  risk_level: DEFAULT_ROUTE_FIELDS.risk_level,
  routing_priority: DEFAULT_ROUTE_FIELDS.routing_priority,
})

// ==================== 统计卡片计算属性 ====================
// 取自后端全量聚合接口 /admin/agent-pool/stats（AdminAgentPoolService.list_pool_stats），
// 不能用当前页列表长度代替，否则翻页/改页长时统计数字会随页面变化而失真。

const statsSummary = computed<PoolStatsItem>(() => stats.value[0] || { total: 0, enabled: 0, healthy: 0 })
const totalConfigs = computed(() => statsSummary.value.total)
const enabledConfigs = computed(() => statsSummary.value.enabled)
const healthyConfigs = computed(() => statsSummary.value.healthy)

// ==================== Agent 池配置方法 ====================

const loadPoolConfigs = async () => {
  loading.value = true
  try {
    // 主数据（配置列表）必须成功，否则页面无内容
    const configResult = await listAgentPoolConfigs({
      current_page: filters.value.current_page,
      page_size: filters.value.page_size,
    })
    // request 返回完整 {code, message, data} 对象，data 中包含 list 和 paginator
    const configData = (configResult as { data?: { list?: AgentPoolConfig[]; paginator?: { total_record?: number } } }).data
    configs.value = configData?.list || []
    total.value = configData?.paginator?.total_record || 0
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.agentPool.loadFailed')))
    configs.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
  // 辅助数据（统计/App 名称映射）由各自权限决定，失败不影响主列表可用性
  await Promise.allSettled([loadStats(), loadApps()])
}
const { page: listPage, pageSize: listPageSize } = paginationFromState(filters)
const { onPageChange, onPageSizeChange } = usePagination({
  page: listPage,
  pageSize: listPageSize,
  total,
  reload: loadPoolConfigs,
})



// 统计卡数据：独立请求，失败时保留旧值并提示（不阻断列表）
const loadStats = async () => {
  try {
    const statsResult = await getAgentPoolStats()
    const statsData = (statsResult as { data?: { list?: PoolStatsItem[] } }).data
    stats.value = statsData?.list || []
  } catch {
    // 静默降级：统计不可用不应影响配置列表浏览
    stats.value = []
  }
}

// App 名称映射：需要 app:read 权限；无权限时降级为展示截断 UUID
const loadApps = async () => {
  try {
    const appResult = await listAdminApps({ current_page: 1, page_size: 100 })
    apps.value = appResult.list || []
  } catch {
    apps.value = []
  }
}

const openCreate = () => {
  editMode.value = false
  editingId.value = ''
  form.value = {
    app_id: '',
    enabled: true,
    cost_level: 'medium',
    capabilities: [],
    task_types: [],
    ...DEFAULT_ROUTE_FIELDS,
  }
  modalVisible.value = true
}

const openEdit = (config: AgentPoolConfig) => {
  editMode.value = true
  editingId.value = config.id
  const metadata = config.metadata || {}
  // 路由治理字段从 App.agent_metadata 预填（apps 为 loadAdminApps 结果，包含 agent_metadata）；
  // 若对应 app 不在已加载列表，回退默认值。
  const app = apps.value.find((a) => a.id === config.app_id)
  const appMeta: Partial<AgentMetadata> = app?.agent_metadata || {}
  form.value = {
    app_id: config.app_id,
    enabled: config.enabled,
    cost_level: (metadata.cost_level as string) || 'medium',
    capabilities: [...((metadata.capabilities as string[]) || [])],
    task_types: [...((metadata.task_types as string[]) || [])],
    primary_pool: appMeta.primary_pool || DEFAULT_ROUTE_FIELDS.primary_pool,
    risk_level: appMeta.risk_level || DEFAULT_ROUTE_FIELDS.risk_level,
    routing_priority: appMeta.routing_priority ?? DEFAULT_ROUTE_FIELDS.routing_priority,
  }
  modalVisible.value = true
}

/**
 * 提交池配置。原 AgentPoolConfig 保存逻辑不变；路由治理字段单独经
 * updateAdminAppMetadata(app_id, mergedMetadata) 走 PATCH /admin/apps/<id> 持久化。
 * 由于后端对 agent_metadata 是整体归一化（缺失字段回填默认值），提交时必须以现有
 * agent_metadata 为基底合并三个字段，避免把其余字段（cost_level/model_tier/model_id 等）覆盖清空。
 */
const submit = async () => {
  actionLoading.value = true
  try {
    const payload = {
      app_id: form.value.app_id,
      enabled: form.value.enabled,
      metadata: {
        cost_level: form.value.cost_level,
        capabilities: form.value.capabilities,
        task_types: form.value.task_types,
      },
    }
    if (editMode.value) {
      await updateAgentPoolConfig(editingId.value, payload)
      Message.success(t('admin.agentPool.updated'))
    } else {
      await createAgentPoolConfig(payload)
      Message.success(t('admin.agentPool.created'))
    }

    // 路由治理字段持久化到 App.agent_metadata
    if (form.value.app_id) {
      const app = apps.value.find((a) => a.id === form.value.app_id)
      const baseMetadata = app?.agent_metadata || {}
      // 归属 App 不在已加载列表时只提交三个治理字段；后端对 agent_metadata 整体归一化
      // （缺失字段回填默认值），因此按「部分字段」提交是可接受的，此处断言对齐服务声明。
      await updateAdminAppMetadata(form.value.app_id, {
        ...baseMetadata,
        primary_pool: form.value.primary_pool,
        risk_level: form.value.risk_level,
        routing_priority: form.value.routing_priority,
        // 能力标签与任务类型必须落进 **App.agent_metadata**：
        // 候选打分（AgentCandidateCollector）与指挥官 Agent 清单读的都是这里；
        // 只写进 AgentPoolConfig.metadata 等于「配了不生效」（2026-10-19 修）。
        capabilities: form.value.capabilities,
        task_types: form.value.task_types,
      } as AgentMetadata)
    }

    modalVisible.value = false
    await loadPoolConfigs()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.agentPool.saveFailed')))
  } finally {
    actionLoading.value = false
  }
}

const toggleStatus = async (config: AgentPoolConfig, enabled: boolean) => {
  actionLoading.value = true
  try {
    await setAgentPoolStatus(config.id, enabled)
    Message.success(enabled ? t('admin.agentPool.statusEnabled') : t('admin.agentPool.statusDisabled'))
    await loadPoolConfigs()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.agentPool.updateStatusFailed')))
  } finally {
    actionLoading.value = false
  }
}

const runHealthCheck = async (config: AgentPoolConfig) => {
  actionLoading.value = true
  try {
    await checkAgentHealth(config.id)
    Message.success(t('admin.agentPool.healthCheckDone'))
    await loadPoolConfigs()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.agentPool.healthCheckFailed')))
  } finally {
    actionLoading.value = false
  }
}

const remove = async (config: AgentPoolConfig) => {
  // 删除不可逆（后端直接物理删除），必须二次确认
  const confirmed = await new Promise<boolean>((resolve) => {
    Modal.warning({
      title: t('admin.agentPool.deleteConfirmTitle'),
      content: t('admin.agentPool.deleteConfirmContent', { app: getAppLabel(config.app_id) }),
      hideCancel: false,
      okText: t('common.actions.confirm'),
      cancelText: t('common.cancel'),
      onOk: () => resolve(true),
      onCancel: () => resolve(false),
      onClose: () => resolve(false),
    })
  })
  if (!confirmed) return
  actionLoading.value = true
  try {
    await deleteAgentPoolConfig(config.id)
    Message.success(t('admin.agentPool.deleted'))
    await loadPoolConfigs()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.agentPool.deleteFailed')))
  } finally {
    actionLoading.value = false
  }
}

onMounted(loadPoolConfigs)
</script>

<template>
  <section class="space-y-6">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 class="text-2xl font-semibold text-slate-900">{{ t('admin.agentPool.title') }}</h1>
        <p class="mt-1 text-sm text-slate-500">{{ t('admin.agentPool.description') }}</p>
      </div>
      <div class="flex items-center gap-3">
        <a href="/admin/tool-governance" class="text-sm font-semibold text-blue-600 hover:underline">
          {{ t('admin.agentPool.crossNav.viewToolGovernance') }}
        </a>
        <a href="/admin/sub-pool-definition" class="text-sm font-semibold text-blue-600 hover:underline">
          {{ t('admin.agentPool.tabSubPool') }}
        </a>
      </div>
    </header>

    <!-- 治理模式状态栏 -->
    <GovernanceModeBanner />

    <!-- 统计卡片 -->
    <section class="grid gap-4 md:grid-cols-3">
      <article class="rounded-xl border border-slate-200 bg-white p-4">
        <div class="flex items-center justify-between">
          <p class="text-sm text-slate-500">{{ t('admin.agentPool.statTotal') }}</p>
          <span class="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-slate-100 text-slate-500">
            <icon-apps />
          </span>
        </div>
        <strong class="mt-2 block text-3xl font-semibold text-slate-900">{{ totalConfigs }}</strong>
      </article>
      <article class="rounded-xl border border-slate-200 bg-white p-4">
        <div class="flex items-center justify-between">
          <p class="text-sm text-slate-500">{{ t('admin.agentPool.statEnabled') }}</p>
          <span class="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-blue-50 text-blue-600">
            <icon-poweroff />
          </span>
        </div>
        <strong class="mt-2 block text-3xl font-semibold text-blue-600">{{ enabledConfigs }}</strong>
      </article>
      <article class="rounded-xl border border-slate-200 bg-white p-4">
        <div class="flex items-center justify-between">
          <p class="text-sm text-slate-500">{{ t('admin.agentPool.statHealthy') }}</p>
          <span class="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-green-50 text-green-600">
            <icon-heart-fill />
          </span>
        </div>
        <strong class="mt-2 block text-3xl font-semibold text-green-600">{{ healthyConfigs }}</strong>
      </article>
    </section>

    <!-- 工具栏 -->
    <section class="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white p-4">
      <div class="text-sm text-slate-500">
        {{ t('admin.agentPool.title') }}
      </div>
      <a-button type="primary" :disabled="!canManage" @click="openCreate">
        <template #icon><icon-plus /></template>
        {{ t('admin.agentPool.createConfig') }}
      </a-button>
    </section>

    <a-spin :loading="loading" class="block">
      <div class="overflow-hidden rounded-xl border border-slate-200 bg-white">
        <table class="w-full text-left text-sm">
          <thead class="bg-slate-50 text-slate-500">
            <tr>
              <th class="p-3 font-medium">{{ t('admin.agentPool.appId') }}</th>
              <th class="p-3 font-medium" style="width: 200px">{{ t('admin.agentPool.presetPromptSummary') }}</th>
              <th class="p-3 font-medium">{{ t('admin.agentPool.costLevel') }}</th>
              <th class="p-3 font-medium">{{ t('admin.agentPool.capabilities') }}</th>
              <th class="p-3 font-medium">{{ t('admin.agentPool.status') }}</th>
              <th class="p-3 font-medium">{{ t('admin.agentPool.healthStatus') }}</th>
              <th class="p-3 font-medium">{{ t('admin.agentPool.actions') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!configs.length">
              <td class="p-6 text-center text-slate-400" colspan="7">
                <a-empty :description="t('admin.agentPool.empty')" />
              </td>
            </tr>
            <tr v-for="config in configs" :key="config.id" class="border-t border-slate-100 hover:bg-slate-50/60">
              <td class="p-3">
                <div class="flex items-center gap-2.5">
                  <span
                    class="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-[11px] font-semibold tracking-wide text-white"
                    :style="getAgentAvatarStyle(`${config.id}:${getAppLabel(config.app_id)}`)"
                  >
                    {{ getAgentAvatarText(getAppLabel(config.app_id)) }}
                  </span>
                  <a-tooltip :content="config.app_id" position="tl" mini>
                    <div class="max-w-[180px] truncate cursor-help font-medium text-slate-800">{{ getAppLabel(config.app_id) }}</div>
                  </a-tooltip>
                </div>
              </td>
              <td class="p-3">
                <a-tooltip
                  v-if="config.preset_prompt_summary"
                  :content="config.preset_prompt_summary"
                  position="tl"
                  mini
                >
                  <div class="max-w-[200px] truncate cursor-help text-slate-600">{{ config.preset_prompt_summary }}</div>
                </a-tooltip>
                <span v-else class="text-slate-300">—</span>
              </td>
              <td class="p-3">
                <a-tag :color="costColor(getCostLevel(config))" size="small">{{ costLabel(getCostLevel(config)) }}</a-tag>
              </td>
              <td class="p-3">
                <div class="flex flex-wrap gap-1">
                  <a-tag v-for="cap in getCapabilities(config)" :key="cap" size="small" color="cyan">{{ cap }}</a-tag>
                  <span v-if="!getCapabilities(config).length" class="text-slate-300">-</span>
                </div>
              </td>
              <td class="p-3">
                <a-switch
                  :model-value="config.enabled"
                  :loading="actionLoading"
                  :disabled="!canManage"
                  @change="(v: string | number | boolean) => toggleStatus(config, Boolean(v))"
                />
              </td>
              <td class="p-3">
                <a-tag :color="healthColor(config.health_status)" size="small">{{ healthLabel(config.health_status) }}</a-tag>
              </td>
              <td class="p-3">
                <a-space>
                  <a-button size="mini" :disabled="!canManage" @click="runHealthCheck(config)">{{ t('admin.agentPool.healthCheck') }}</a-button>
                  <a-button
                    size="mini"
                    :disabled="!canManage"
                    :data-testid="`pool-edit-${config.id}`"
                    @click="openEdit(config)"
                    >{{ t('admin.agentPool.edit') }}</a-button
                  >
                  <a-button size="mini" status="danger" :disabled="!canManage" @click="remove(config)">{{ t('admin.agentPool.remove') }}</a-button>
                </a-space>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </a-spin>

    <div class="mt-3 flex justify-end">
      <AppPagination
        :total="total"
        :current="filters.current_page"
        :page-size="filters.page_size"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
    </div>

    <!-- Agent 池配置 弹窗 -->
    <a-modal
      v-model:visible="modalVisible"
      :title="editMode ? t('admin.agentPool.editTitle') : t('admin.agentPool.createTitle')"
      :ok-loading="actionLoading"
      :mask-closable="false"
      @ok="submit"
    >
      <a-form :model="form" layout="vertical">
        <a-form-item :label="t('admin.agentPool.appId')" field="app_id">
          <a-select
            v-model="form.app_id"
            :placeholder="t('admin.agentPool.appIdPlaceholder')"
            :disabled="editMode"
            :loading="appSearchLoading"
            :options="appOptions"
            allow-search
            allow-clear
            :filterable="false"
            @search="searchApps"
          />
        </a-form-item>
        <a-form-item :label="t('admin.agentPool.costLevel')" field="cost_level">
          <a-select v-model="form.cost_level">
            <a-option v-for="cost in COST_LEVELS" :key="cost" :value="cost">{{ costLabel(cost) }}</a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.agentPool.capabilities')" field="capabilities">
          <a-select v-model="form.capabilities" multiple allow-search allow-create :placeholder="t('admin.agentPool.capabilitiesPlaceholder')">
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.agentPool.taskTypes')" field="task_types">
          <a-select v-model="form.task_types" multiple allow-search allow-create>
            <a-option value="qa">{{ t('admin.agentPool.taskTypeLabels.qa') }}</a-option>
            <a-option value="analysis">{{ t('admin.agentPool.taskTypeLabels.analysis') }}</a-option>
            <a-option value="workflow">{{ t('admin.agentPool.taskTypeLabels.workflow') }}</a-option>
            <a-option value="tool_use">{{ t('admin.agentPool.taskTypeLabels.tool_use') }}</a-option>
            <a-option value="coding">{{ t('admin.agentPool.taskTypeLabels.coding') }}</a-option>
            <a-option value="research">{{ t('admin.agentPool.taskTypeLabels.research') }}</a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.agentPool.formEnabled')" field="enabled">
          <a-switch v-model="form.enabled" />
        </a-form-item>
        <!-- 路由治理字段：归属 App.agent_metadata，经 PATCH /admin/apps/<id> 持久化 -->
        <a-form-item :label="t('admin.agentPool.primaryPool')" field="primary_pool">
          <a-select
            v-model="form.primary_pool"
            :data-testid="`pool-edit-primary-pool`"
            allow-search
          >
            <a-option v-for="pool in PRIMARY_POOL_OPTIONS" :key="pool" :value="pool">
              {{ poolLabel(pool) }}
            </a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.agentPool.riskLevel')" field="risk_level">
          <a-select v-model="form.risk_level" :data-testid="`pool-edit-risk-level`">
            <a-option v-for="risk in RISK_LEVEL_OPTIONS" :key="risk" :value="risk">
              {{ routeRiskLabel(risk) }}
            </a-option>
          </a-select>
        </a-form-item>
        <a-form-item :label="t('admin.agentPool.routingPriority')" field="routing_priority">
          <a-input-number
            v-model="form.routing_priority"
            :data-testid="`pool-edit-routing-priority`"
            :min="0"
            :max="1000"
          />
        </a-form-item>
      </a-form>
    </a-modal>
  </section>
</template>
