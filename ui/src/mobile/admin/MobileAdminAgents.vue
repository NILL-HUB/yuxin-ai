<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import {
  listAgents,
  listAssignablePermissions,
  updateAgent,
  type AdminAgent,
  type AssignablePermission,
} from '@/shared/services/admin-agents'
import { getErrorMessage } from '@/shared/utils/error'
import { getAgentAvatarStyle, getAgentAvatarText } from '@/admin/utils/admin-agent-display'

const { t } = useI18n()
const router = useRouter()

const agents = ref<AdminAgent[]>([])
const permissions = ref<AssignablePermission[]>([])
const loading = ref(false)
const error = ref('')
const savingId = ref('')
const editingId = ref('')
const selected = ref<Set<string>>(new Set())

const editingAgent = computed(() => agents.value.find((item) => item.id === editingId.value) || null)

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    const [agentRows, permissionRows] = await Promise.all([
      listAgents(),
      listAssignablePermissions(),
    ])
    agents.value = agentRows
    permissions.value = permissionRows
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.mobile.agents.loadFailed'))
  } finally {
    loading.value = false
  }
}

const openEditor = (agent: AdminAgent) => {
  editingId.value = agent.id
  selected.value = new Set(agent.granted_permissions)
}

const togglePermission = (code: string) => {
  const next = new Set(selected.value)
  if (next.has(code)) next.delete(code)
  else next.add(code)
  selected.value = next
}

const payloadFor = (agent: AdminAgent, granted: string[], enabled = agent.enabled) => ({
  name: agent.name,
  description: agent.description,
  granted_permissions: granted,
  automation_policy: agent.automation_policy || {},
  budget_config: agent.budget_config || {},
  enabled,
})

const savePermissions = async () => {
  const agent = editingAgent.value
  if (!agent) return
  savingId.value = agent.id
  try {
    const updated = await updateAgent(
      agent.id,
      payloadFor(agent, Array.from(selected.value)),
    )
    agents.value = agents.value.map((item) => (item.id === updated.id ? updated : item))
    editingId.value = ''
    Message.success(t('admin.workspace.mobile.agents.saved'))
  } catch (err) {
    Message.error(getErrorMessage(err, t('admin.workspace.common.retry')))
  } finally {
    savingId.value = ''
  }
}

const toggleEnabled = async (agent: AdminAgent) => {
  savingId.value = agent.id
  try {
    const updated = await updateAgent(
      agent.id,
      payloadFor(agent, agent.granted_permissions, !agent.enabled),
    )
    agents.value = agents.value.map((item) => (item.id === updated.id ? updated : item))
  } catch (err) {
    Message.error(getErrorMessage(err, t('admin.workspace.common.retry')))
  } finally {
    savingId.value = ''
  }
}

onMounted(load)
</script>

<template>
  <div class="mag-page">
    <header class="mag-head">
      <div>
        <h1>{{ t('admin.workspace.mobile.agents.title') }}</h1>
        <p>{{ t('admin.workspace.mobile.agents.subtitle') }}</p>
      </div>
      <div class="mag-head-actions">
        <button class="mag-ghost" :disabled="loading" @click="load">{{ t('admin.workspace.common.refresh') }}</button>
        <button class="mag-ghost" @click="router.push('/admin/m/chat')">{{ t('admin.workspace.nav.chat') }}</button>
      </div>
    </header>

    <p v-if="error" class="mag-error">{{ error }}</p>
    <p v-if="!loading && !agents.length" class="mag-empty">{{ t('admin.workspace.mobile.agents.empty') }}</p>

    <article v-for="agent in agents" :key="agent.id" class="mag-card">
      <div class="mag-agent">
        <span class="mag-avatar" :style="getAgentAvatarStyle(agent.id)">
          {{ getAgentAvatarText(agent.name) }}
        </span>
        <div class="mag-agent-main">
          <div class="mag-agent-title">
            <strong>{{ agent.name }}</strong>
            <span class="mag-state" :class="{ 'is-off': !agent.enabled }">
              {{ agent.enabled ? t('admin.workspace.mobile.agents.enabled') : t('admin.workspace.mobile.agents.disabled') }}
            </span>
          </div>
          <p>{{ agent.description || '—' }}</p>
          <span class="mag-count">
            {{ t('admin.workspace.mobile.agents.permissions') }} {{ agent.granted_permissions.length }}
          </span>
        </div>
      </div>

      <div class="mag-actions">
        <button
          class="mag-btn"
          :disabled="savingId === agent.id"
          @click="toggleEnabled(agent)"
        >
          {{ agent.enabled ? t('admin.workspace.mobile.agents.disable') : t('admin.workspace.mobile.agents.enable') }}
        </button>
        <button class="mag-btn mag-btn--primary" @click="openEditor(agent)">
          {{ t('admin.workspace.mobile.agents.permissions') }}
        </button>
      </div>

      <div v-if="editingId === agent.id" class="mag-editor">
        <p class="mag-editor-title">{{ t('admin.workspace.mobile.agents.permissionTitle') }}</p>
        <p v-if="!permissions.length" class="mag-empty">{{ t('admin.workspace.mobile.agents.noPermission') }}</p>
        <label v-for="permission in permissions" :key="permission.code" class="mag-perm">
          <input
            type="checkbox"
            :checked="selected.has(permission.code)"
            @change="togglePermission(permission.code)"
          />
          <span>
            <strong>{{ permission.name }}</strong>
            <small>{{ permission.code }}</small>
          </span>
        </label>
        <button
          class="mag-save"
          :disabled="savingId === agent.id"
          @click="savePermissions"
        >
          {{ savingId === agent.id ? t('admin.workspace.mobile.login.submitting') : t('admin.workspace.mobile.agents.save') }}
        </button>
      </div>
    </article>
  </div>
</template>

<style scoped>
.mag-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 14px 24px;
}

.mag-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.mag-head h1 {
  margin: 0;
  font-size: 20px;
  color: var(--color-text-1);
}

.mag-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--color-text-3);
}

.mag-head-actions {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.mag-ghost {
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 5px 9px;
  font-size: 11px;
}

.mag-error {
  margin: 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
  font-size: 12px;
}

.mag-empty {
  margin: 18px 0;
  text-align: center;
  font-size: 12px;
  color: var(--color-text-3);
}

.mag-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--color-border-2);
  border-radius: 12px;
  background: var(--color-bg-2);
}

.mag-agent {
  display: flex;
  gap: 10px;
}

.mag-avatar {
  width: 40px;
  height: 40px;
  flex: 0 0 40px;
  border-radius: 11px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--color-white);
  font-size: 13px;
  font-weight: 700;
}

.mag-agent-main {
  min-width: 0;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.mag-agent-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.mag-agent-title strong {
  font-size: 14px;
  color: var(--color-text-1);
}

.mag-state {
  font-size: 10px;
  color: var(--aicss-accent);
}

.mag-state.is-off {
  color: var(--color-text-3);
}

.mag-agent-main p {
  margin: 0;
  font-size: 11px;
  color: var(--color-text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mag-count {
  font-size: 10px;
  color: var(--color-text-3);
}

.mag-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.mag-btn {
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 12px;
  font-size: 12px;
}

.mag-btn--primary {
  border-color: var(--aicss-accent);
  background: var(--aicss-accent);
  color: var(--color-white);
}

.mag-editor {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 52vh;
  overflow-y: auto;
  padding-top: 8px;
  border-top: 1px solid var(--color-border-1);
}

.mag-editor-title {
  margin: 0 0 2px;
  font-size: 12px;
  font-weight: 600;
  color: var(--color-text-2);
}

.mag-perm {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 6px 4px;
  font-size: 12px;
  color: var(--color-text-1);
}

.mag-perm input {
  margin-top: 2px;
}

.mag-perm span {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.mag-perm strong {
  font-weight: 500;
}

.mag-perm small {
  font-size: 10px;
  color: var(--color-text-3);
}

.mag-save {
  position: sticky;
  bottom: 0;
  height: 38px;
  margin-top: 6px;
  border: none;
  border-radius: 9px;
  background: var(--aicss-accent);
  color: var(--color-white);
  font-size: 13px;
}
</style>
