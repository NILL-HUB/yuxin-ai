<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import {
  createScheduleTask,
  enableScheduleTask,
  listScheduleTasks,
  runScheduleTaskNow,
  type ScheduleTaskItem,
} from '@/shared/services/schedule-task'
import { listAgents, type AdminAgent } from '@/shared/services/admin-agents'
import { getErrorMessage } from '@/shared/utils/error'
import { formatAgentTime } from '@/admin/utils/admin-agent-display'

const { t } = useI18n()

const loading = ref(false)
const error = ref('')
const tasks = ref<ScheduleTaskItem[]>([])
const actionId = ref('')
// 管理端按归属拆 tab：管理员任务（全部启停）/ 用户任务（仅启用中，支持用户搜索）
type AdminScheduleTab = 'admin' | 'user'
const activeTab = ref<AdminScheduleTab>('admin')
const userSearchInput = ref('')
const userKeyword = ref('')

const switchTab = (tab: AdminScheduleTab) => {
  if (activeTab.value === tab) return
  activeTab.value = tab
  void load()
}

const applyUserSearch = () => {
  userKeyword.value = userSearchInput.value.trim()
  void load()
}

// 新建任务（管理端 Agent 的定时/主动执行）：管理员 Agent 工作台只在移动端，
// 此前该页只有 列表/启停/立即运行，"创建"没有任何入口 —— schedule_task
// 里 admin_agent_id 历史 0 条，管理端 Agent 因此从未被定时驱动过（2026-11-20 实测）。
const showCreate = ref(false)
const agents = ref<AdminAgent[]>([])
const creating = ref(false)
const form = ref({
  admin_agent_id: '',
  name: '',
  prompt: '',
  cron_expression: '0 0 9 * * *',
})

const loadAgents = async () => {
  if (agents.value.length) return
  try {
    agents.value = await listAgents()
    if (!form.value.admin_agent_id && agents.value.length) {
      form.value.admin_agent_id = agents.value[0].id
    }
  } catch {
    agents.value = []
  }
}

const openCreate = async () => {
  showCreate.value = true
  await loadAgents()
}

const submitCreate = async () => {
  if (creating.value) return
  if (!form.value.admin_agent_id) {
    Message.error(t('admin.workspace.mobile.noAgent'))
    return
  }
  if (!form.value.name.trim() || !form.value.prompt.trim()) {
    Message.error(t('admin.workspace.mobile.scheduleRequired'))
    return
  }
  creating.value = true
  try {
    await createScheduleTask(
      {
        name: form.value.name.trim(),
        prompt: form.value.prompt.trim(),
        cron_expression: form.value.cron_expression.trim(),
        admin_agent_id: form.value.admin_agent_id,
        task_type: 'admin_agent_chat',
      },
      true,
    )
    Message.success(t('admin.workspace.mobile.scheduleCreated'))
    showCreate.value = false
    form.value = { admin_agent_id: form.value.admin_agent_id, name: '', prompt: '', cron_expression: '0 0 9 * * *' }
    await load()
  } catch (err) {
    Message.error(getErrorMessage(err, t('admin.workspace.common.retry')))
  } finally {
    creating.value = false
  }
}

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    const isUserTab = activeTab.value === 'user'
    const res = await listScheduleTasks(
      1,
      100,
      true,
      undefined,
      activeTab.value,
      isUserTab ? true : undefined,
      isUserTab ? userKeyword.value || undefined : undefined,
    )
    tasks.value = res.data.items || []
  } catch (err) {
    error.value = getErrorMessage(err, t('admin.workspace.common.retry'))
  } finally {
    loading.value = false
  }
}

const toggle = async (task: ScheduleTaskItem) => {
  actionId.value = `${task.id}:toggle`
  try {
    await enableScheduleTask(task.id, !task.enabled, true)
    Message.success(t('admin.workspace.mobile.scheduleUpdated'))
    await load()
  } catch (err) {
    Message.error(getErrorMessage(err, t('admin.workspace.common.retry')))
  } finally {
    actionId.value = ''
  }
}

const runNow = async (task: ScheduleTaskItem) => {
  actionId.value = `${task.id}:run`
  try {
    await runScheduleTaskNow(task.id, true)
    Message.success(t('admin.workspace.mobile.runStarted'))
    await load()
  } catch (err) {
    Message.error(getErrorMessage(err, t('admin.workspace.common.retry')))
  } finally {
    actionId.value = ''
  }
}

onMounted(load)
</script>

<template>
  <div class="ms-page">
    <header class="ms-head">
      <div>
        <h1>{{ t('admin.workspace.nav.schedules') }}</h1>
        <p>{{ t('admin.workspace.capabilities.schedulesHint') }}</p>
      </div>
      <div class="ms-head-actions">
        <button class="ms-refresh" @click="openCreate">{{ t('admin.workspace.mobile.newSchedule') }}</button>
        <button class="ms-refresh" :disabled="loading" @click="load">{{ t('admin.workspace.common.refresh') }}</button>
      </div>
    </header>

    <div class="ms-tabs" role="tablist">
      <button
        type="button"
        role="tab"
        class="ms-tab"
        :class="{ 'is-active': activeTab === 'admin' }"
        :aria-selected="activeTab === 'admin'"
        @click="switchTab('admin')"
      >
        {{ t('space.schedules.tabAdminTasks') }}
      </button>
      <button
        type="button"
        role="tab"
        class="ms-tab"
        :class="{ 'is-active': activeTab === 'user' }"
        :aria-selected="activeTab === 'user'"
        @click="switchTab('user')"
      >
        {{ t('space.schedules.tabUserTasks') }}
      </button>
    </div>

    <div v-if="activeTab === 'user'" class="ms-search">
      <input
        v-model="userSearchInput"
        class="ms-input"
        :placeholder="t('space.schedules.userSearchPlaceholder')"
        @keyup.enter="applyUserSearch"
      />
      <button type="button" class="ms-refresh" :disabled="loading" @click="applyUserSearch">
        {{ t('common.actions.search') }}
      </button>
    </div>

    <section v-if="showCreate" class="ms-card ms-form">
      <label class="ms-field">
        <span>{{ t('admin.workspace.mobile.agent') }}</span>
        <select v-model="form.admin_agent_id" class="ms-input">
          <option v-for="agent in agents" :key="agent.id" :value="agent.id">{{ agent.name }}</option>
        </select>
      </label>
      <label class="ms-field">
        <span>{{ t('admin.workspace.mobile.scheduleName') }}</span>
        <input v-model="form.name" class="ms-input" maxlength="100" />
      </label>
      <label class="ms-field">
        <span>{{ t('admin.workspace.mobile.schedulePrompt') }}</span>
        <textarea v-model="form.prompt" class="ms-input ms-textarea" rows="3" maxlength="4000" />
      </label>
      <label class="ms-field">
        <span>{{ t('admin.workspace.mobile.scheduleCron') }}</span>
        <input v-model="form.cron_expression" class="ms-input" />
        <small class="ms-hint">{{ t('admin.workspace.mobile.scheduleCronHint') }}</small>
      </label>
      <div class="ms-actions">
        <button :disabled="creating" @click="showCreate = false">{{ t('admin.workspace.mobile.scheduleCancel') }}</button>
        <button :disabled="creating" class="ms-primary" @click="submitCreate">
          {{ t('admin.workspace.mobile.scheduleCreate') }}
        </button>
      </div>
    </section>

    <p v-if="error" class="ms-error">{{ error }}</p>
    <p v-if="!loading && !tasks.length" class="ms-empty">
      {{ activeTab === 'user' && userKeyword ? t('space.schedules.userSearchEmpty') : t('admin.workspace.mobile.noSchedules') }}
    </p>

    <article v-for="task in tasks" :key="task.id" class="ms-card">
      <div class="ms-card-head">
        <strong>{{ task.name }}</strong>
        <span class="ms-state" :class="{ 'is-off': !task.enabled }">
          {{ task.enabled ? t('admin.workspace.mobile.enable') : t('admin.workspace.mobile.disable') }}
        </span>
      </div>
      <p class="ms-prompt">{{ task.cron_humanized || task.cron_expression }} · {{ task.prompt }}</p>
      <div class="ms-meta">
        <span>{{ task.owner_type === 'admin' ? t('space.schedules.ownerPlatform') : task.owner_name ? t('space.schedules.ownerUserWithName', { name: task.owner_name }) : t('space.schedules.ownerUser') }}</span>
        <span>{{ t('admin.workspace.mobile.lastRun') }}：{{ task.last_run_at ? formatAgentTime(task.last_run_at) : t('admin.workspace.mobile.never') }}</span>
        <span>{{ t('admin.workspace.mobile.nextRun') }}：{{ task.next_run_at ? formatAgentTime(task.next_run_at) : '-' }}</span>
      </div>
      <div class="ms-actions">
        <button :disabled="Boolean(actionId)" @click="runNow(task)">
          {{ t('admin.workspace.mobile.runNow') }}
        </button>
        <button :disabled="Boolean(actionId)" @click="toggle(task)">
          {{ task.enabled ? t('admin.workspace.mobile.disable') : t('admin.workspace.mobile.enable') }}
        </button>
      </div>
    </article>
  </div>
</template>

<style scoped>
.ms-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 14px 24px;
}

.ms-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.ms-head h1 {
  margin: 0;
  font-size: 20px;
  color: var(--color-text-1);
}

.ms-head p {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--color-text-3);
}

.ms-head-actions {
  display: flex;
  gap: 6px;
}

.ms-tabs {
  display: flex;
  gap: 6px;
}

.ms-tab {
  flex: 1;
  border: 1px solid var(--color-border-2);
  border-radius: 999px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 10px;
  font-size: 12px;
}

.ms-tab.is-active {
  border-color: var(--aicss-accent);
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent);
  font-weight: 600;
}

.ms-search {
  display: flex;
  gap: 6px;
}

.ms-search .ms-input {
  flex: 1;
  min-width: 0;
}

.ms-form {
  gap: 10px;
}

.ms-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--color-text-2);
}

.ms-input {
  width: 100%;
  box-sizing: border-box;
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-1);
  padding: 7px 9px;
  font-size: 13px;
}

.ms-textarea {
  resize: vertical;
}

.ms-hint {
  color: var(--color-text-3);
}

.ms-actions .ms-primary {
  border-color: var(--aicss-accent);
  color: var(--aicss-accent);
  font-weight: 600;
}

.ms-refresh {
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 10px;
  font-size: 12px;
}

.ms-error {
  margin: 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--aicss-danger-soft);
  color: var(--aicss-danger);
  font-size: 12px;
}

.ms-empty {
  margin: 24px 0;
  text-align: center;
  font-size: 12px;
  color: var(--color-text-3);
}

.ms-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  border: 1px solid var(--color-border-2);
  border-radius: 12px;
  background: var(--color-bg-2);
}

.ms-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ms-card-head strong {
  font-size: 14px;
  color: var(--color-text-1);
}

.ms-state {
  font-size: 11px;
  color: var(--aicss-accent);
}

.ms-state.is-off {
  color: var(--color-text-3);
}

.ms-prompt {
  margin: 0;
  font-size: 12px;
  color: var(--color-text-2);
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.ms-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 11px;
  color: var(--color-text-3);
}

.ms-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.ms-actions button {
  border: 1px solid var(--color-border-2);
  border-radius: 8px;
  background: var(--color-bg-2);
  color: var(--color-text-2);
  padding: 6px 12px;
  font-size: 12px;
}
</style>
