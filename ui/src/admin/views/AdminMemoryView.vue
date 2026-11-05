<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppButton from '@/shared/components/AppButton.vue'
import MemoryGraphView from '@/user/components/memory/MemoryGraphView.vue'
import MemoryNodeDetail from '@/user/components/memory/MemoryNodeDetail.vue'
import { listCustomerUsers } from '@/admin/services/admin-customer-users'
import { listAgents } from '@/shared/services/admin-agents'
import {
  decayAdminMemory,
  getAdminMemoryCluster,
  getAdminMemoryDetail,
  getAdminMemoryGraph,
  type AdminMemoryOwnerParams,
  type AdminMemoryOwnerType,
} from '@/admin/services/admin-memory'
import type { CustomerUser } from '@/admin/models/admin-customer-user'
import type { AdminAgent } from '@/shared/services/admin-agents'
import type {
  ClusterSubgraph,
  MemoryDetail,
  MemoryGraphData,
} from '@/shared/models/memory-graph'
import { getErrorMessage } from '@/shared/utils/error'

const { t } = useI18n()

const OWNER_TYPES: Array<{ value: AdminMemoryOwnerType; label: string }> = [
  { value: 'self', label: 'ownerSelf' },
  { value: 'user', label: 'ownerUser' },
  { value: 'agent', label: 'ownerAgent' },
]

const ownerType = ref<AdminMemoryOwnerType>('self')
const users = ref<CustomerUser[]>([])
const agents = ref<AdminAgent[]>([])
const userKeyword = ref('')
const selectedUserId = ref('')
const selectedAgentId = ref('')
const selectedUserLabel = ref('')
const selectedAgentLabel = ref('')
const usersLoading = ref(false)
const agentsLoading = ref(false)
let searchTimer: ReturnType<typeof setTimeout> | null = null
let searchSeq = 0

const graph = ref<MemoryGraphData | null>(null)
const graphLoading = ref(false)
const activeCluster = ref('')
const subgraph = ref<ClusterSubgraph | null>(null)
const subgraphLoading = ref(false)
const selectedNodeId = ref('')
const detail = ref<MemoryDetail | null>(null)
const detailLoading = ref(false)
const decaySaving = ref(false)

const ownerParams = computed<AdminMemoryOwnerParams>(() => ({
  owner_type: ownerType.value,
  account_id: selectedUserId.value || undefined,
  agent_id: selectedAgentId.value || undefined,
}))

const ownerTitle = computed(() => {
  if (ownerType.value === 'user') return selectedUserLabel.value || t('admin.memory.ownerUser')
  if (ownerType.value === 'agent') return selectedAgentLabel.value || t('admin.memory.ownerAgent')
  return t('admin.memory.ownerSelf')
})

const hasSelection = computed(() => {
  if (ownerType.value === 'user') return Boolean(selectedUserId.value)
  if (ownerType.value === 'agent') return Boolean(selectedAgentId.value)
  return true
})

const canShowGraph = computed(() => Boolean(graph.value?.clusters?.length))

const searchUsers = async (autoSelect = false) => {
  const seq = ++searchSeq
  const keyword = userKeyword.value.trim()
  usersLoading.value = true
  try {
    const result = await listCustomerUsers({
      keyword,
      current_page: 1,
      page_size: 20,
    })
    // 丢弃过期响应：输入过程中先后发出多个请求时，慢的旧响应不能覆盖新结果
    if (seq !== searchSeq || keyword !== userKeyword.value.trim()) return
    users.value = result.list || []
    // 显式搜索（按钮/回车）只有一个结果时直接选中，少一步点击；
    // 输入过程中的自动过滤不抢选中，避免每敲一个字就切图。
    if (autoSelect && users.value.length === 1) {
      selectedUserId.value = users.value[0].id
      selectedUserLabel.value = users.value[0].name || users.value[0].email || ''
      await loadGraph()
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.memory.loadFailed')))
  } finally {
    usersLoading.value = false
  }
}

const handleKeywordChange = () => {
  if (ownerType.value !== 'user') return
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    void searchUsers(false)
  }, 300)
}

const loadAgents = async () => {
  agentsLoading.value = true
  try {
    agents.value = await listAgents()
    if (agents.value.length === 1) {
      selectedAgentId.value = agents.value[0].id
      selectedAgentLabel.value = agents.value[0].name
      await loadGraph()
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.memory.loadFailed')))
  } finally {
    agentsLoading.value = false
  }
}

const resetGraph = () => {
  graph.value = null
  subgraph.value = null
  activeCluster.value = ''
  selectedNodeId.value = ''
  detail.value = null
}

const loadGraph = async () => {
  if (!hasSelection.value) {
    resetGraph()
    return
  }
  graphLoading.value = true
  resetGraph()
  try {
    graph.value = await getAdminMemoryGraph(ownerParams.value)
    const first = graph.value?.clusters?.[0]
    if (first) {
      await selectCluster(first.memory_type)
    }
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.memory.loadFailed')))
  } finally {
    graphLoading.value = false
  }
}

const selectCluster = async (clusterType: string) => {
  activeCluster.value = clusterType
  selectedNodeId.value = ''
  detail.value = null
  subgraphLoading.value = true
  try {
    subgraph.value = await getAdminMemoryCluster(clusterType, ownerParams.value)
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.memory.loadFailed')))
  } finally {
    subgraphLoading.value = false
  }
}

const loadDetail = async (nodeId: string) => {
  selectedNodeId.value = nodeId
  detailLoading.value = true
  try {
    detail.value = await getAdminMemoryDetail(nodeId, ownerParams.value)
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.memory.loadFailed')))
  } finally {
    detailLoading.value = false
  }
}

const handleDecay = async (factor: number) => {
  if (!selectedNodeId.value) return
  decaySaving.value = true
  try {
    await decayAdminMemory(selectedNodeId.value, factor, ownerParams.value)
    Message.success(t('admin.memory.decaySuccess'))
    await loadDetail(selectedNodeId.value)
    if (activeCluster.value) await selectCluster(activeCluster.value)
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.memory.decayFailed')))
  } finally {
    decaySaving.value = false
  }
}

const switchOwnerType = async (value: AdminMemoryOwnerType) => {
  if (ownerType.value === value) return
  ownerType.value = value
  selectedUserId.value = ''
  selectedAgentId.value = ''
  selectedUserLabel.value = ''
  selectedAgentLabel.value = ''
  resetGraph()
  if (value === 'self') {
    await loadGraph()
    return
  }
  if (value === 'user') await searchUsers(false)
  if (value === 'agent') await loadAgents()
}

const selectUser = async (user: CustomerUser) => {
  selectedUserId.value = user.id
  selectedUserLabel.value = user.name || user.email || ''
  await loadGraph()
}

const selectAgent = async (agent: AdminAgent) => {
  selectedAgentId.value = agent.id
  selectedAgentLabel.value = agent.name
  await loadGraph()
}

onMounted(() => {
  void loadGraph()
})

onBeforeUnmount(() => {
  if (searchTimer) clearTimeout(searchTimer)
})
watch(ownerType, () => {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
})
</script>

<template>
  <AppPageScroll>
    <div class="admin-memory-page">
      <header class="page-header">
        <div>
          <h1 class="page-title">{{ t('admin.memory.title') }}</h1>
          <p class="page-subtitle">{{ t('admin.memory.subtitle') }}</p>
        </div>
      </header>

      <div class="memory-layout">
        <!-- 左：查看对象选择 -->
        <aside class="owner-panel">
          <div class="owner-tabs">
            <button
              v-for="option in OWNER_TYPES"
              :key="option.value"
              type="button"
              class="owner-tab"
              :class="{ 'is-active': ownerType === option.value }"
              @click="switchOwnerType(option.value)"
            >
              {{ t(`admin.memory.${option.label}`) }}
            </button>
          </div>

          <div v-if="ownerType === 'user'" class="owner-content">
            <div class="search-row">
              <a-input-search
                v-model="userKeyword"
                :placeholder="t('admin.memory.userPlaceholder')"
                :loading="usersLoading"
                allow-clear
                @change="handleKeywordChange"
                @search="searchUsers(true)"
                @press-enter="searchUsers(true)"
              />
              <AppButton size="small" :loading="usersLoading" @click="searchUsers(true)">
                {{ t('admin.memory.search') }}
              </AppButton>
            </div>
            <div v-if="users.length === 0" class="owner-empty">{{ t('admin.memory.emptyUsers') }}</div>
            <div v-else class="entity-list">
              <button
                v-for="user in users"
                :key="user.id"
                type="button"
                class="entity-item"
                :class="{ 'is-active': selectedUserId === user.id }"
                @click="selectUser(user)"
              >
                <span class="entity-avatar">{{ (user.name || user.email || '?').slice(0, 1) }}</span>
                <span class="entity-text">
                  <span class="entity-name">{{ user.name || t('admin.memory.unknownUser') }}</span>
                  <span class="entity-meta">{{ user.email || user.id.slice(0, 8) }}</span>
                </span>
              </button>
            </div>
          </div>

          <div v-else-if="ownerType === 'agent'" class="owner-content">
            <div v-if="agents.length === 0" class="owner-empty">{{ t('admin.memory.emptyAgents') }}</div>
            <div v-else class="entity-list">
              <button
                v-for="agent in agents"
                :key="agent.id"
                type="button"
                class="entity-item"
                :class="{ 'is-active': selectedAgentId === agent.id }"
                @click="selectAgent(agent)"
              >
                <span class="entity-avatar">{{ agent.name.slice(0, 1) }}</span>
                <span class="entity-text">
                  <span class="entity-name">{{ agent.name }}</span>
                  <span class="entity-meta">{{ agent.description || agent.id.slice(0, 8) }}</span>
                </span>
              </button>
            </div>
          </div>

          <div v-else class="owner-content">
            <p class="owner-hint">{{ t('admin.memory.selfHint') }}</p>
          </div>
        </aside>

        <!-- 中：图谱 -->
        <section class="graph-panel">
          <AppCard variant="outline" padding="medium" class="graph-card">
            <div class="graph-head">
              <div class="graph-title-wrap">
                <h3 class="graph-title">{{ ownerTitle }}</h3>
                <span v-if="graph" class="graph-meta">
                  {{ t('admin.memory.totalNodes', { count: graph.total_nodes }) }}
                </span>
              </div>
              <div v-if="canShowGraph" class="cluster-bar">
                <AppButton
                  v-for="cluster in graph?.clusters || []"
                  :key="cluster.memory_type"
                  size="small"
                  :variant="activeCluster === cluster.memory_type ? 'primary' : 'ghost'"
                  @click="selectCluster(cluster.memory_type)"
                >
                  {{ cluster.memory_type }} · {{ cluster.node_count }}
                </AppButton>
              </div>
            </div>

            <div v-if="graphLoading" class="graph-state"><a-spin /></div>
            <AppEmpty
              v-else-if="!hasSelection"
              variant="page"
              :title="t('admin.memory.selectOwnerHint')"
            />
            <AppEmpty
              v-else-if="!canShowGraph"
              variant="page"
              :title="t('admin.memory.emptyGraph')"
            />
            <div v-else class="graph-canvas">
              <MemoryGraphView
                :subgraph="subgraph"
                :loading="subgraphLoading"
                @select-node="loadDetail"
              />
            </div>
          </AppCard>
        </section>

        <!-- 下：节点详情（选中节点后才展开，避免空白第三列挤压图谱） -->
        <aside v-if="selectedNodeId || detailLoading" class="detail-panel">
          <AppCard variant="outline" padding="none" class="detail-card">
            <MemoryNodeDetail
              :detail="detail"
              :loading="detailLoading"
              :decay-saving="decaySaving"
              :show-lifecycle-actions="false"
              @decay="handleDecay"
              @select-related="loadDetail"
            />
          </AppCard>
        </aside>
      </div>
    </div>
  </AppPageScroll>
</template>

<style scoped>
.admin-memory-page {
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.page-title {
  margin: 0;
  font-size: 22px;
  font-weight: 600;
  color: var(--aicss-text);
}
.page-subtitle {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--aicss-text-muted);
}
.memory-layout {
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr);
  align-items: start;
  gap: 16px;
  min-height: 620px;
}
.owner-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface);
}
.owner-tabs {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.owner-tab {
  width: 100%;
  padding: 8px 10px;
  border: 1px solid transparent;
  border-radius: var(--aicss-radius-sm);
  background: transparent;
  color: var(--aicss-text-2);
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}
.owner-tab:hover {
  background: var(--aicss-surface-2);
}
.owner-tab.is-active {
  border-color: color-mix(in srgb, var(--aicss-accent) 35%, var(--aicss-border));
  background: color-mix(in srgb, var(--aicss-accent) 8%, var(--aicss-surface));
  color: var(--aicss-accent);
  font-weight: 600;
}
.owner-content {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 0;
}
.search-row {
  display: flex;
  align-items: center;
  gap: 6px;
}
.search-row :deep(.arco-input-wrapper) {
  flex: 1;
  min-width: 0;
}
.owner-hint {
  margin: 0;
  font-size: 12px;
  line-height: 18px;
  color: var(--aicss-text-muted);
}
.owner-empty {
  padding: 12px 0;
  font-size: 12px;
  color: var(--aicss-text-muted);
}
.entity-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 420px;
  overflow-y: auto;
}
.entity-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 8px;
  border: 1px solid transparent;
  border-radius: var(--aicss-radius-sm);
  background: transparent;
  text-align: left;
  cursor: pointer;
}
.entity-item:hover {
  background: var(--aicss-surface-2);
}
.entity-item.is-active {
  border-color: color-mix(in srgb, var(--aicss-accent) 35%, var(--aicss-border));
  background: color-mix(in srgb, var(--aicss-accent) 8%, var(--aicss-surface));
}
.entity-avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 26px;
  height: 26px;
  border-radius: 999px;
  background: var(--aicss-surface-2);
  color: var(--aicss-text-2);
  font-size: 11px;
  font-weight: 600;
}
.entity-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.entity-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--aicss-text);
}
.entity-meta {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--aicss-text-muted);
}
.graph-panel,
.detail-panel {
  min-width: 0;
}
.detail-panel {
  grid-column: 2;
}
.graph-card {
  display: flex;
  flex-direction: column;
  min-height: 620px;
}
.graph-head {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 10px;
}
.graph-title-wrap {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}
.graph-title {
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 15px;
  font-weight: 600;
  color: var(--aicss-text);
}
.graph-meta {
  flex-shrink: 0;
  font-size: 11px;
  color: var(--aicss-text-muted);
}
.cluster-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.graph-canvas {
  height: 560px;
  min-height: 560px;
}
.graph-canvas :deep(.graph-shell) {
  border-color: var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
}
.graph-canvas :deep(.graph-shell) {
  height: 100% !important;
}
.graph-state {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 480px;
}
.detail-card {
  min-height: 360px;
}
@media (max-width: 1280px) {
  .memory-layout {
    grid-template-columns: 210px minmax(0, 1fr);
  }
}
@media (max-width: 1000px) {
  .memory-layout {
    grid-template-columns: 200px minmax(0, 1fr);
  }
  .graph-canvas {
    height: 480px;
    min-height: 480px;
  }
}
@media (max-width: 800px) {
  .memory-layout {
    grid-template-columns: minmax(0, 1fr);
  }
  .detail-panel {
    grid-column: 1;
  }
  .owner-tabs {
    flex-direction: row;
  }
  .owner-tab {
    flex: 1;
    text-align: center;
  }
  .entity-list {
    max-height: 220px;
  }
}
</style>
