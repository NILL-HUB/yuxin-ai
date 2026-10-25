<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import GovernanceModeBanner from '@/shared/components/GovernanceModeBanner.vue'
import { useAdminStore } from '@/shared/stores/admin'
import AgentRoutingConfigView from '@/admin/views/AgentRoutingConfigView.vue'
import ToolGovernanceView from '@/admin/views/ToolGovernanceView.vue'
import SubPoolDefinitionView from '@/admin/views/sub-pool-definition/index.vue'

type GovernanceTab = 'definitions' | 'agents' | 'tools'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const adminStore = useAdminStore()

const canManageAgents = computed(() => adminStore.hasPermission('agent_pool:read'))
const canManageTools = computed(() => adminStore.hasPermission('tool_governance:read'))

const availableTabs = computed<GovernanceTab[]>(() => {
  const tabs: GovernanceTab[] = []
  if (canManageAgents.value) tabs.push('definitions', 'agents')
  if (canManageTools.value) tabs.push('tools')
  return tabs
})

const normalizeTab = (value: unknown): GovernanceTab | null => {
  const tab = String(value || '')
  return tab === 'definitions' || tab === 'agents' || tab === 'tools' ? tab : null
}

const firstAllowedTab = computed<GovernanceTab>(() => availableTabs.value[0] || 'definitions')
const activeTab = ref<GovernanceTab>(
  normalizeTab(route.query.tab) && availableTabs.value.includes(normalizeTab(route.query.tab) as GovernanceTab)
    ? (normalizeTab(route.query.tab) as GovernanceTab)
    : firstAllowedTab.value,
)

const syncTabFromRoute = () => {
  const requested = normalizeTab(route.query.tab)
  if (requested && availableTabs.value.includes(requested)) {
    activeTab.value = requested
    return
  }
  if (!availableTabs.value.includes(activeTab.value)) {
    activeTab.value = firstAllowedTab.value
  }
  if (requested !== activeTab.value) {
    void router.replace({ query: { ...route.query, tab: activeTab.value } })
  }
}

const handleTabChange = (key: string | number) => {
  const tab = normalizeTab(key)
  if (!tab || !availableTabs.value.includes(tab)) return
  activeTab.value = tab
  void router.replace({
    query: { ...route.query, tab },
  })
}

watch(
  () => route.query.tab,
  () => syncTabFromRoute(),
)

watch(availableTabs, () => syncTabFromRoute())

onMounted(() => {
  syncTabFromRoute()
})
</script>

<template>
  <section class="space-y-5">
    <header>
      <h1 class="text-2xl font-semibold tracking-tight text-slate-900">
        {{ t('admin.poolGovernance.title') }}
      </h1>
      <p class="mt-1 max-w-4xl text-sm leading-6 text-slate-500">
        {{ t('admin.poolGovernance.description') }}
      </p>
    </header>

    <div class="grid gap-3" :class="canManageAgents && canManageTools ? 'md:grid-cols-3' : 'md:grid-cols-2'">
      <article v-if="canManageAgents" class="rounded-xl border border-slate-200 bg-white p-4">
        <h2 class="text-sm font-semibold text-slate-900">{{ t('admin.poolGovernance.tabs.definitions') }}</h2>
        <p class="mt-1 text-xs leading-5 text-slate-500">{{ t('admin.poolGovernance.tabs.definitionsHint') }}</p>
      </article>
      <article v-if="canManageAgents" class="rounded-xl border border-slate-200 bg-white p-4">
        <h2 class="text-sm font-semibold text-slate-900">{{ t('admin.poolGovernance.tabs.agents') }}</h2>
        <p class="mt-1 text-xs leading-5 text-slate-500">{{ t('admin.poolGovernance.tabs.agentsHint') }}</p>
      </article>
      <article v-if="canManageTools" class="rounded-xl border border-slate-200 bg-white p-4">
        <h2 class="text-sm font-semibold text-slate-900">{{ t('admin.poolGovernance.tabs.tools') }}</h2>
        <p class="mt-1 text-xs leading-5 text-slate-500">{{ t('admin.poolGovernance.tabs.toolsHint') }}</p>
      </article>
    </div>

    <GovernanceModeBanner />

    <a-tabs
      v-model:active-key="activeTab"
      type="rounded"
      lazy-load
      @change="handleTabChange"
    >
      <a-tab-pane
        v-if="canManageAgents"
        key="definitions"
        :title="t('admin.poolGovernance.tabs.definitions')"
      >
        <SubPoolDefinitionView embedded />
      </a-tab-pane>
      <a-tab-pane
        v-if="canManageAgents"
        key="agents"
        :title="t('admin.poolGovernance.tabs.agents')"
      >
        <AgentRoutingConfigView />
      </a-tab-pane>
      <a-tab-pane
        v-if="canManageTools"
        key="tools"
        :title="t('admin.poolGovernance.tabs.tools')"
      >
        <ToolGovernanceView embedded />
      </a-tab-pane>
    </a-tabs>
  </section>
</template>
