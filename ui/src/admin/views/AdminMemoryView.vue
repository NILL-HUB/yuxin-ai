<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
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

const ownerType = ref<AdminMemoryOwnerType>('self')
const users = ref<CustomerUser[]>([])
const agents = ref<AdminAgent[]>([])
const userKeyword = ref('')
const selectedUserId = ref('')
const selectedAgentId = ref('')
const usersLoading = ref(false)
const agentsLoading = ref(false)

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

const canLoad = computed(() => {
  if (ownerType.value === 'user') return Boolean(selectedUserId.value)
  if (ownerType.value === 'agent') return Boolean(selectedAgentId.value)
  return true
})

const searchUsers = async () => {
  usersLoading.value = true
  try {
    const result = await listCustomerUsers({
      keyword: userKeyword.value.trim(),
      current_page: 1,
      page_size: 20,
    })
    users.value = result.list || []
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.memory.loadFailed')))
  } finally {
    usersLoading.value = false
  }
}

const loadAgents = async () => {
  agentsLoading.value = true
  try {
    agents.value = await listAgents()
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
  if (!canLoad.value) return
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

const switchOwnerType = (value: string | number | boolean) => {
  ownerType.value = value as AdminMemoryOwnerType
  selectedUserId.value = ''
  selectedAgentId.value = ''
  resetGraph()
  if (ownerType.value === 'user' && users.value.length === 0) void searchUsers()
  if (ownerType.value === 'agent' && agents.value.length === 0) void loadAgents()
  if (ownerType.value === 'self') void loadGraph()
}

onMounted(loadGraph)
</script>

<template>
  <AppPageScroll>
    <div class="admin-memory-page">
      <h2 class="page-title">{{ t('admin.memory.title') }}</h2>

      <AppCard variant="outline" padding="medium">
        <a-radio-group
          :model-value="ownerType"
          type="button"
          @change="switchOwnerType"
        >
          <a-radio value="self">{{ t('admin.memory.ownerSelf') }}</a-radio>
          <a-radio value="user">{{ t('admin.memory.ownerUser') }}</a-radio>
          <a-radio value="agent">{{ t('admin.memory.ownerAgent') }}</a-radio>
        </a-radio-group>

        <div v-if="ownerType === 'user'" class="owner-picker">
          <a-input-search
            v-model="userKeyword"
            :placeholder="t('admin.memory.userPlaceholder')"
            :loading="usersLoading"
            allow-clear
            @search="searchUsers"
            @press-enter="searchUsers"
          />
          <div v-if="users.length === 0" class="hint">{{ t('admin.memory.emptyUsers') }}</div>
          <div v-else class="entity-list">
            <button
              v-for="user in users"
              :key="user.id"
              type="button"
              class="entity-item"
              :class="{ 'is-active': selectedUserId === user.id }"
              @click="selectedUserId = user.id; loadGraph()"
            >
              <span class="entity-name">{{ user.name || user.email || user.id.slice(0, 8) }}</span>
              <span class="entity-meta">{{ user.email }}</span>
            </button>
          </div>
        </div>

        <div v-if="ownerType === 'agent'" class="owner-picker">
          <div v-if="agents.length === 0" class="hint">{{ t('admin.memory.emptyAgents') }}</div>
          <div v-else class="entity-list">
            <button
              v-for="agent in agents"
              :key="agent.id"
              type="button"
              class="entity-item"
              :class="{ 'is-active': selectedAgentId === agent.id }"
              @click="selectedAgentId = agent.id; loadGraph()"
            >
              <span class="entity-name">{{ agent.name }}</span>
              <span class="entity-meta">{{ agent.description }}</span>
            </button>
          </div>
        </div>
      </AppCard>

      <div v-if="canLoad" class="graph-layout">
        <AppCard variant="outline" padding="medium">
          <div class="cluster-bar">
            <AppButton
              v-for="cluster in graph?.clusters || []"
              :key="cluster.memory_type"
              size="small"
              :variant="activeCluster === cluster.memory_type ? 'primary' : 'ghost'"
              @click="selectCluster(cluster.memory_type)"
            >
              {{ cluster.memory_type }} · {{ cluster.node_count }}
            </AppButton>
            <span v-if="graph" class="total">
              {{ t('admin.memory.totalNodes', { count: graph.total_nodes }) }}
            </span>
          </div>
          <div v-if="graphLoading" class="loading-block"><a-spin /></div>
          <AppEmpty
            v-else-if="!graph || graph.clusters.length === 0"
            variant="inline"
            :title="t('admin.memory.emptyGraph')"
          />
          <template v-else>
            <MemoryGraphView
              :subgraph="subgraph"
              :loading="subgraphLoading"
              @select-node="loadDetail"
            />
            <p v-if="!activeCluster" class="hint">{{ t('admin.memory.selectHint') }}</p>
          </template>
        </AppCard>

        <AppCard variant="outline" padding="medium">
          <MemoryNodeDetail
            :detail="detail"
            :loading="detailLoading"
            :decay-saving="decaySaving"
            :show-lifecycle-actions="false"
            @decay="handleDecay"
            @select-related="loadDetail"
          />
        </AppCard>
      </div>
    </div>
  </AppPageScroll>
</template>

<style scoped>
.admin-memory-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.page-title {
  font-size: 20px;
  font-weight: 600;
  color: var(--aicss-text);
}
.owner-picker {
  margin-top: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.entity-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  max-height: 180px;
  overflow-y: auto;
}
.entity-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px;
  border: 1px solid var(--aicss-border);
  border-radius: var(--aicss-radius-sm);
  background: var(--aicss-surface);
  text-align: left;
  cursor: pointer;
}
.entity-item.is-active {
  border-color: var(--aicss-accent);
  background: var(--aicss-accent-soft);
}
.entity-name {
  font-size: 13px;
  color: var(--aicss-text);
}
.entity-meta,
.hint {
  font-size: 12px;
  color: var(--aicss-text-muted);
}
.graph-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 380px;
  gap: 16px;
  min-height: 520px;
}
.cluster-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}
.total {
  margin-left: auto;
  font-size: 12px;
  color: var(--aicss-text-muted);
}
.loading-block {
  display: flex;
  justify-content: center;
  padding: 48px 0;
}
@media (max-width: 1100px) {
  .graph-layout {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
