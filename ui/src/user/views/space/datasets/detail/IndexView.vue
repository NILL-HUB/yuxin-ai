<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { useGetKnowledgeBase } from '@/user/hooks/use-knowledge-base'
import UsagePanel from './components/UsagePanel.vue'
import PartitionTreeNav from './components/PartitionTreeNav.vue'
import MaterialGrid from './components/MaterialGrid.vue'
import MaterialDetailDrawer from './components/MaterialDetailDrawer.vue'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'

const route = useRoute()
const { t } = useI18n()
const knowledgeBaseId = computed(() => String(route.params.dataset_id ?? ''))

const { knowledgeBase: dataset, loadKnowledgeBase } = useGetKnowledgeBase()
if (knowledgeBaseId.value) void loadKnowledgeBase(knowledgeBaseId.value)

const currentPartition = ref('')
const gridKey = ref(0)
const drawerDocId = ref<string | null>(null)
const drawerVisible = ref(false)

const openDocument = (documentId: string) => {
  drawerDocId.value = documentId
  drawerVisible.value = true
}

const onDeleted = () => {
  drawerVisible.value = false
}
</script>

<template>
  <AppPageScroll max-width="7xl" padding="lg" gap="md">
    <div class="flex items-center justify-between">
      <router-link :to="{ name: 'my-knowledge' }">
        <a-button size="mini" type="text" class="!text-text-2">
          <template #icon><icon-left /></template>
          <span class="max-w-[320px] truncate">{{ dataset.name || '' }}</span>
        </a-button>
      </router-link>
      <router-link
        :to="{ name: 'space-datasets-documents-list', params: { dataset_id: knowledgeBaseId } }"
      >
        <a-button type="primary" size="small">
          {{ t('space.datasets.documents.addFile') }}
        </a-button>
      </router-link>
    </div>

    <UsagePanel />

    <div class="grid min-h-0 flex-1 grid-cols-1 gap-4 overflow-hidden rounded-2xl border border-border-c bg-surface shadow-sm lg:grid-cols-[220px_minmax(0,1fr)]">
      <aside class="min-h-0 max-h-56 overflow-y-auto border-b border-border-c pt-2 lg:max-h-none lg:border-b-0 lg:border-r">
        <PartitionTreeNav :knowledge-base-id="knowledgeBaseId" @select="currentPartition = $event" />
      </aside>
      <section class="min-h-0 p-4">
        <MaterialGrid
          :key="gridKey"
          :knowledge-base-id="knowledgeBaseId"
          :partition-id="currentPartition"
          @open="openDocument"
        />
      </section>
    </div>

    <MaterialDetailDrawer
      v-model:visible="drawerVisible"
      :knowledge-base-id="knowledgeBaseId"
      :document-id="drawerDocId"
      @deleted="onDeleted"
      @updated="gridKey += 1"
    />
  </AppPageScroll>
</template>