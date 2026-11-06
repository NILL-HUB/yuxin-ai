<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import AppCard from '@/shared/components/AppCard.vue'
import AppTag from '@/shared/components/AppTag.vue'
import { useAdminStore } from '@/shared/stores/admin'

const { t } = useI18n()
const router = useRouter()
const adminStore = useAdminStore()

const cards = computed(() => [
  { key: 'agents', to: '/admin/workspace/agents', permission: 'agent_pool:read' },
  { key: 'tools', to: '/admin/tools', permission: 'tool:read' },
  { key: 'mcp', to: '/admin/mcp', permission: 'mcp:read' },
  { key: 'cli', to: '/admin/cli', permission: 'cli:read' },
  { key: 'skills', to: '/admin/skills', permission: 'skill:read' },
  { key: 'knowledge', to: '/admin/system-knowledge', permission: 'system_knowledge:read' },
  { key: 'models', to: '/admin/models', permission: 'model_pool:read' },
  { key: 'schedules', to: '/admin/workspace/schedules', permission: 'schedule_task:read' },
  { key: 'memory', to: '/admin/memory', permission: 'memory:read' },
  { key: 'audit', to: '/admin/audit-logs', permission: 'audit_log:read' },
].filter((card) => !card.permission || adminStore.hasPermission(card.permission)))
</script>

<template>
  <div class="capabilities-page">
    <div class="capabilities-head">
      <h3>{{ t('admin.workspace.capabilities.title') }}</h3>
      <p>{{ t('admin.workspace.capabilities.description') }}</p>
    </div>
    <div class="capability-grid">
      <AppCard
        v-for="card in cards"
        :key="card.key"
        variant="surface"
        padding="medium"
        interactive
        @click="router.push(card.to)"
      >
        <div class="capability-card">
          <div class="capability-card-head">
            <span class="capability-name">{{ t(`admin.workspace.capabilities.${card.key}`) }}</span>
            <AppTag variant="neutral">{{ t('admin.workspace.common.open') }}</AppTag>
          </div>
          <p>{{ t(`admin.workspace.capabilities.${card.key}Hint`) }}</p>
        </div>
      </AppCard>
    </div>
  </div>
</template>

<style scoped>
.capabilities-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.capabilities-head h3 {
  margin: 0;
  font-size: 16px;
  color: var(--color-text-1);
}

.capabilities-head p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--color-text-3);
}

.capability-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 12px;
}

.capability-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-height: 84px;
}

.capability-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.capability-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--color-text-1);
}

.capability-card p {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--color-text-3);
}
</style>
