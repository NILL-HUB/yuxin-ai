<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import AppCard from '@/shared/components/AppCard.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { semanticLabel } from '@/admin/utils/semantic-labels'
import {
  getAgentEvolutionOverview,
  type AgentEvolutionOverview,
} from '@/shared/services/admin-agent-evolution'

const { t } = useI18n()
const loading = ref(false)
const overview = ref<AgentEvolutionOverview | null>(null)

const items = computed(() => overview.value?.items || [])

const load = async () => {
  loading.value = true
  try {
    const resp = await getAgentEvolutionOverview(100)
    overview.value = resp.data
  } catch {
    overview.value = null
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <AppPageScroll>
    <div class="flex flex-col gap-4 p-4">
      <header class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 class="text-lg font-semibold text-text">{{ t('admin.agentEvolution.title') }}</h1>
          <p class="mt-1 text-sm text-muted">{{ t('admin.agentEvolution.subtitle') }}</p>
        </div>
        <span class="text-xs text-subtle">
          {{ t('admin.agentEvolution.totals', {
            managed: overview?.totals.managed ?? 0,
            published: overview?.totals.published ?? 0,
          }) }}
        </span>
      </header>

      <a-spin :loading="loading" class="block">
        <AppEmpty
          v-if="!loading && !items.length"
          :title="t('admin.agentEvolution.emptyTitle')"
          :hint="t('admin.agentEvolution.emptyHint')"
        />
        <div v-else class="flex flex-col gap-3">
          <AppCard
            v-for="item in items"
            :key="item.signature"
            variant="outline"
            padding="medium"
          >
            <template #title>
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-medium text-text">{{ item.app_name || item.signature }}</span>
                <AppTag :variant="item.status === 'published' ? 'success' : 'neutral'">
                  {{ semanticLabel('app_status', item.status, '—') }}
                </AppTag>
                <AppTag v-if="item.managed" variant="brand">
                  {{ t('admin.agentEvolution.managedTag') }}
                </AppTag>
              </div>
            </template>
            <p class="truncate text-xs text-subtle" :title="item.signature">{{ item.signature }}</p>
            <div class="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-subtle">
              <span>{{ t('admin.agentEvolution.stats.samples') }}: {{ item.sample_count }}</span>
              <span>{{ t('admin.agentEvolution.stats.evolutions') }}: {{ item.evolution_count }}</span>
              <span>{{ t('admin.agentEvolution.stats.calls') }}: {{ item.episodes }}</span>
              <span>{{ t('admin.agentEvolution.stats.used') }}: {{ item.used_episodes }}</span>
              <span>{{ t('admin.agentEvolution.stats.failed') }}: {{ item.failed }}</span>
              <span v-if="item.last_evolved_at">
                {{ t('admin.agentEvolution.lastEvolved') }}: {{ item.last_evolved_at.slice(0, 16).replace('T', ' ') }}
              </span>
            </div>
            <p v-if="item.last_error" class="mt-2 text-xs text-orange-500">
              {{ item.last_error }}
            </p>
          </AppCard>
        </div>
      </a-spin>
    </div>
  </AppPageScroll>
</template>
