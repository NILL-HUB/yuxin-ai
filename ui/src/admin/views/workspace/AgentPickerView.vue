<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import AppButton from '@/shared/components/AppButton.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppTag from '@/shared/components/AppTag.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import { listAgents, type AdminAgent } from '@/shared/services/admin-agents'
import { getErrorMessage } from '@/shared/utils/error'
import { getAgentAvatarStyle, getAgentAvatarText } from '@/admin/utils/admin-agent-display'

const { t } = useI18n()
const router = useRouter()

const agents = ref<AdminAgent[]>([])
const loading = ref(false)
const error = ref('')
const keyword = ref('')

const filtered = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  if (!text) return agents.value
  return agents.value.filter((agent) =>
    `${agent.name} ${agent.description}`.toLowerCase().includes(text),
  )
})

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    agents.value = await listAgents()
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.common.retry'))
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="picker-page">
    <div class="picker-head">
      <div>
        <h3>{{ t('admin.workspace.chat.selectTitle') }}</h3>
        <p>{{ t('admin.workspace.chat.selectHint') }}</p>
      </div>
      <div class="picker-actions">
        <input v-model="keyword" class="picker-search" :placeholder="t('admin.workspace.chat.searchPlaceholder')" />
        <AppButton variant="outline" size="small" :loading="loading" @click="load">
          {{ t('admin.workspace.common.refresh') }}
        </AppButton>
      </div>
    </div>

    <div v-if="error" class="picker-error">
      <span>{{ error }}</span>
      <AppButton variant="text" size="small" @click="load">{{ t('admin.workspace.common.retry') }}</AppButton>
    </div>

    <AppEmpty v-if="!loading && !filtered.length" variant="page" :title="t('admin.workspace.chat.empty')">
      <template #actions>
        <AppButton variant="primary" size="small" @click="router.push('/admin/workspace/agents')">
          {{ t('admin.workspace.chat.goAgents') }}
        </AppButton>
      </template>
    </AppEmpty>

    <div v-else class="picker-grid">
      <AppCard
        v-for="agent in filtered"
        :key="agent.id"
        variant="surface"
        padding="medium"
        interactive
        @click="router.push(`/admin/workspace/chat/${agent.id}`)"
      >
        <div class="agent-card">
          <div class="agent-avatar" :style="getAgentAvatarStyle(agent.id)">
            {{ getAgentAvatarText(agent.name) }}
          </div>
          <div class="agent-info">
            <div class="agent-title">
              <span>{{ agent.name }}</span>
              <AppTag :variant="agent.enabled ? 'success' : 'neutral'">
                {{ agent.enabled ? t('admin.workspace.chat.enabled') : t('admin.workspace.chat.disabled') }}
              </AppTag>
            </div>
            <p>{{ agent.description || '—' }}</p>
            <div class="agent-meta">
              <span>{{ t('admin.workspace.chat.permissionCount', { count: agent.granted_permissions.length }) }}</span>
              <span>{{ t('admin.workspace.chat.start') }}</span>
            </div>
          </div>
        </div>
      </AppCard>
    </div>
  </div>
</template>

<style scoped>
.picker-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.picker-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.picker-head h3 {
  margin: 0;
  font-size: 16px;
  color: var(--color-text-1);
}

.picker-head p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--color-text-3);
}

.picker-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.picker-search {
  height: 32px;
  min-width: 220px;
  padding: 0 10px;
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-1);
  font-size: 13px;
}

.picker-error {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--color-danger-light-3);
  border-radius: 8px;
  color: var(--color-danger-6);
  background: var(--color-danger-light-1);
}

.picker-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: 12px;
}

.agent-card {
  display: flex;
  gap: 12px;
  align-items: flex-start;
}

.agent-avatar {
  width: 42px;
  height: 42px;
  flex: 0 0 42px;
  border-radius: 12px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  font-size: 14px;
  font-weight: 700;
}

.agent-info {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.agent-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 600;
  color: var(--color-text-1);
}

.agent-info p {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--color-text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  min-height: 36px;
}

.agent-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
  color: var(--color-text-3);
}
</style>
