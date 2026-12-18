<script setup lang="ts">
import { formatScheduleFrequency } from '@/shared/utils/schedule-display'
import { computed, onMounted, ref } from 'vue'
import { isAdminRoute } from '@/shared/utils/realm'
import { useRoute, useRouter } from 'vue-router'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { getErrorMessage } from '@/shared/utils/error'
import { formatTimestampLong } from '@/shared/utils/time-formatter'
import {
  deleteScheduleTask,
  enableScheduleTask,
  listScheduleTaskRuns,
  listScheduleTasks,
  runScheduleTaskNow,
  type ScheduleTaskItem,
  type ScheduleTaskRunItem,
} from '@/shared/services/schedule-task'
import CreateScheduleWizard from './CreateScheduleWizard.vue'
import UserRecycleBinDeleteModal from '@/user/components/recycle-bin/UserRecycleBinDeleteModal.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import { usePagination } from '@/shared/hooks/use-pagination'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import PlainTextBlock from '@/shared/components/markdown/PlainTextBlock.vue'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()

// admin 上下文检测：admin 路由带 realm: 'admin' 且路径以 /admin/ 开头
const isAdminContext = computed(() => isAdminRoute(route.path, route.meta))

// 从管理端 Agent 页跳转而来时按 agent_id 过滤（Agent 页的「定时任务」入口）
const agentFilter = computed(() => String(route.query.agent_id || ''))

const loading = ref(false)
const tasks = ref<ScheduleTaskItem[]>([])
const total = ref(0)
const page = ref(1)
// 管理端全局板块默认一次展示 50 条（当前规模下用户+平台任务一页可见，便于直接启停）
const pageSize = ref(isAdminContext.value ? 50 : 20)

// 管理端定时任务按归属拆成「管理员任务 / 用户任务」两个 tab，不混在同一列表：
// - 管理员任务（平台任务）：全部启停状态都显示
// - 用户任务：数量大，只显示启用中的，并支持按用户ID/用户名检索
type AdminScheduleTab = 'admin' | 'user'
const activeAdminTab = ref<AdminScheduleTab>('admin')
const showOwnerColumn = computed(() => isAdminContext.value && activeAdminTab.value === 'user')
const switchAdminTab = (tab: AdminScheduleTab) => {
  if (activeAdminTab.value === tab) return
  activeAdminTab.value = tab
  page.value = 1
  void loadTasks()
}

// 管理端用户任务检索：按用户ID（user_no）/用户名（username）/姓名/邮箱/账号ID 查询
const adminUserSearchInput = ref('')
const adminUserKeyword = ref('')
const handleAdminUserSearch = (value?: string | Event) => {
  if (typeof value === 'string') adminUserSearchInput.value = value
  adminUserKeyword.value = adminUserSearchInput.value.trim()
  page.value = 1
  void loadTasks()
}

const loadTasks = async () => {
  loading.value = true
  try {
    const adminTab = isAdminContext.value ? activeAdminTab.value : undefined
    const isUserTab = isAdminContext.value && activeAdminTab.value === 'user'
    const res = await listScheduleTasks(
      page.value,
      pageSize.value,
      isAdminContext.value,
      agentFilter.value,
      adminTab,
      isUserTab ? true : undefined,
      isUserTab ? adminUserKeyword.value || undefined : undefined,
    )
    tasks.value = res.data.items || []
    total.value = res.data.total || 0
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('space.schedules.loadFailed')))
  } finally {
    loading.value = false
  }
}
const { onPageChange, onPageSizeChange } = usePagination({
  page,
  pageSize,
  total,
  reload: loadTasks,
})

// 创建/编辑向导：三步创建向导（编辑模式复用同一组件）
const wizardVisible = ref(false)
const editingTask = ref<ScheduleTaskItem | null>(null)
const openCreateWizard = () => {
  editingTask.value = null
  wizardVisible.value = true
}

const handleWizardCancel = () => {
  wizardVisible.value = false
}

const handleWizardSuccess = () => {
  wizardVisible.value = false
  loadTasks()
}

// 编辑任务：回填已有数据到向导
const openEditWizard = (task: ScheduleTaskItem) => {
  editingTask.value = task
  wizardVisible.value = true
}

// 执行结果：跳转到独立列表页查看每次执行的详细报告
const openRuns = (task: ScheduleTaskItem) => {
  router.push({
    name: isAdminContext.value ? 'admin-schedules-runs' : 'user-schedules-runs',
    params: { task_id: task.id },
    query: {
      name: task.name,
      cron: task.cron_expression,
      cron_humanized: task.cron_humanized,
    },
  })
}

const handleToggleEnabled = async (task: ScheduleTaskItem, enabled: boolean) => {
  try {
    const res = await enableScheduleTask(task.id, enabled, isAdminContext.value)
    task.enabled = res.data.enabled
    Message.success(enabled ? t('space.schedules.enableSuccess') : t('space.schedules.disableSuccess'))
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('space.schedules.loadFailed')))
  }
}

const deleteTarget = ref<ScheduleTaskItem | null>(null)
const deleteLoading = ref(false)
const handleDelete = (task: ScheduleTaskItem) => {
  deleteTarget.value = task
}
const confirmDelete = async (retentionDays: number) => {
  if (!deleteTarget.value) return
  deleteLoading.value = true
  try {
    const resp = await deleteScheduleTask(deleteTarget.value.id, isAdminContext.value, retentionDays)
    Message.success(resp.message || t('space.schedules.deleteSuccess'))
    deleteTarget.value = null
    await loadTasks()
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('space.schedules.loadFailed')))
  } finally {
    deleteLoading.value = false
  }
}

// 运行中的任务 id：立即执行是同步接口，长任务可能跑数十秒，
// 期间按钮必须给 loading 并禁止重复点击（重复点会撞锁返回「正在执行中」）。
const runNowLoadingIds = ref<string[]>([])
const handleRunNow = async (task: ScheduleTaskItem) => {
  if (runNowLoadingIds.value.includes(task.id)) return
  runNowLoadingIds.value = [...runNowLoadingIds.value, task.id]
  Message.info(t('space.schedules.runNowSubmitted'))
  try {
    await runScheduleTaskNow(task.id, isAdminContext.value)
    Message.success(t('space.schedules.runNowSuccess'))
    // 立即执行是同步完成的：刷新行数据与已展开的运行记录，避免仍显示
    //「从未运行 / 0 次」让用户误以为没触发。
    await loadTasks()
    if (expandedRows.value[task.id]) {
      await loadRuns(task, true)
    }
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('space.schedules.runNowFailed')))
  } finally {
    runNowLoadingIds.value = runNowLoadingIds.value.filter((id) => id !== task.id)
  }
}

// 运行记录（表格展开行，惰性加载）
const runsLoading = ref(false)
const runsMap = ref<Record<string, ScheduleTaskRunItem[]>>({})
const expandedRows = ref<Record<string, boolean>>({})

const loadRuns = async (task: ScheduleTaskItem, force = false) => {
  if (!force && runsMap.value[task.id]) return
  runsLoading.value = true
  try {
    const res = await listScheduleTaskRuns(task.id, 1, 10, isAdminContext.value)
    runsMap.value[task.id] = res.data.items || []
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('space.schedules.loadFailed')))
  } finally {
    runsLoading.value = false
  }
}

const toggleExpand = async (task: ScheduleTaskItem) => {
  const willOpen = !expandedRows.value[task.id]
  expandedRows.value = { ...expandedRows.value, [task.id]: willOpen }
  if (!willOpen) return
  await loadRuns(task)
}

const getLastRunStatusText = (task: ScheduleTaskItem) => {
  if (!task.last_run_status) return t('space.schedules.lastRunStatus.never')
  if (task.last_run_status === 'success') return t('space.schedules.lastRunStatus.success')
  if (task.last_run_status === 'failed') return t('space.schedules.lastRunStatus.failed')
  if (task.last_run_status === 'running') return t('space.schedules.lastRunStatus.running')
  return task.last_run_status
}

const getRunStatusText = (status: string) => {
  if (status === 'success') return t('space.schedules.lastRunStatus.success')
  if (status === 'failed') return t('space.schedules.lastRunStatus.failed')
  if (status === 'running') return t('space.schedules.lastRunStatus.running')
  return status
}

// 管理端归属展示：平台任务 / 用户任务 · 账号名
const ownerLabel = (task: ScheduleTaskItem) => {
  if ((task.owner_type || 'user') === 'admin') return t('space.schedules.ownerPlatform')
  if (task.owner_name) return t('space.schedules.ownerUserWithName', { name: task.owner_name })
  return t('space.schedules.ownerUser')
}

// 名称列图标（执行器类型 → 图标）
const typeIcon = (task: ScheduleTaskItem) => {
  if (task.task_type === 'app_execution') return 'icon-apps'
  return 'icon-robot'
}

// 频率列展示：单次任务显示仅执行一次的时刻，interval 显示间隔描述，cron 显示描述/公式
const triggerLabel = (task: ScheduleTaskItem) => {
  // once/interval 按当前语言本地化；cron 回退后端可读化/公式
  const label = formatScheduleFrequency(task, t)
  if (label) return label
  if (task.trigger_type === 'once') return t('space.schedules.triggerOnce')
  if (task.trigger_type === 'interval') return t('space.schedules.triggerInterval')
  return task.cron_expression
}

// 短日期（今天/昨天/MM-DD HH:mm）
// 后端返回秒级时间戳，formatTimestampLong 内部会自行换算毫秒，此处不得重复乘 1000
const formatRunTime = (ts: number | null | undefined) => {
  if (!ts) return '-'
  return formatTimestampLong(ts)
}

onMounted(() => {
  loadTasks()
})
</script>

<template>
  <AppPageScroll
    class="schedule-page"
    :class="{ 'schedule-page--admin': isAdminContext }"
    padding="none"
  >
    <div
      class="mx-auto w-full px-4 py-8 sm:px-6 lg:py-10"
      :class="isAdminContext ? 'max-w-none lg:px-4' : 'max-w-6xl lg:px-10'"
    >
      <!-- 页头 -->
      <header class="flex flex-col gap-5 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <p class="schedule-kicker text-xs font-medium uppercase tracking-wider text-brand">Schedules</p>
          <h1 class="schedule-title mt-1.5 text-3xl font-semibold sm:text-4xl">{{ t('space.schedules.title') }}</h1>
          <p class="mt-2 max-w-xl text-sm leading-relaxed text-muted">让钰见我 在固定时间自动整理资讯、生成报表，并把结果准时送到你手中。</p>
        </div>
        <button
          type="button"
          class="schedule-create-btn inline-flex shrink-0 items-center justify-center gap-2 rounded-[var(--aicss-radius)] px-5 py-3 text-sm font-medium text-white shadow-[var(--aicss-shadow-card)] transition hover:-translate-y-0.5 hover:brightness-110 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-brand-soft"
          @click="openCreateWizard"
        >
          <icon-plus class="h-4 w-4" />
          {{ t('space.schedules.create') }}
        </button>
      </header>

      <!-- 任务表 -->
      <section class="mt-6">
        <div class="overflow-hidden rounded-[var(--aicss-radius)] border border-border-c bg-card shadow-[var(--aicss-shadow-card)]">
          <!-- 表头标题区 -->
          <div class="flex flex-col gap-2 border-b border-border-c px-5 py-4 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div
                v-if="isAdminContext"
                class="schedule-admin-tabs"
                role="tablist"
              >
                <button
                  type="button"
                  role="tab"
                  class="schedule-admin-tab"
                  :class="{ 'is-active': activeAdminTab === 'admin' }"
                  :aria-selected="activeAdminTab === 'admin'"
                  @click="switchAdminTab('admin')"
                >
                  {{ t('space.schedules.tabAdminTasks') }}
                </button>
                <button
                  type="button"
                  role="tab"
                  class="schedule-admin-tab"
                  :class="{ 'is-active': activeAdminTab === 'user' }"
                  :aria-selected="activeAdminTab === 'user'"
                  @click="switchAdminTab('user')"
                >
                  {{ t('space.schedules.tabUserTasks') }}
                </button>
              </div>
              <h2 v-else class="schedule-subtitle text-lg font-semibold">全部任务</h2>
              <p class="mt-0.5 text-xs text-muted">
                共 {{ total }} 个定时任务 · 支持单次、cron 与间隔三种触发方式
              </p>
            </div>
            <div v-if="isAdminContext && activeAdminTab === 'user'" class="flex flex-wrap items-center gap-2">
              <div class="schedule-user-search">
                <a-input-search
                  v-model="adminUserSearchInput"
                  :placeholder="t('space.schedules.userSearchPlaceholder')"
                  allow-clear
                  @search="handleAdminUserSearch"
                  @press-enter="handleAdminUserSearch"
                  @clear="handleAdminUserSearch"
                />
              </div>
            </div>
            <p v-else-if="!isAdminContext" class="flex items-center gap-1.5 text-xs text-muted">
              <icon-history class="h-3.5 w-3.5" />
              点击任务行查看运行记录
            </p>
          </div>

          <!-- 加载骨架 -->
          <div v-if="loading" class="divide-y divide-border-c">
            <div v-for="i in 5" :key="`skeleton-${i}`" class="flex animate-pulse items-center gap-4 px-5 py-4">
              <div class="h-9 w-9 rounded-[var(--aicss-radius)] bg-surface-2"></div>
              <div class="flex-1 space-y-2">
                <div class="h-4 w-1/4 rounded bg-surface-2"></div>
                <div class="h-3 w-1/3 rounded bg-surface-2"></div>
              </div>
              <div class="h-6 w-20 rounded-[var(--aicss-radius)] bg-surface-2"></div>
            </div>
          </div>

          <!-- 空态 -->
          <div
            v-else-if="tasks.length === 0"
            class="flex flex-col items-center rounded-[var(--aicss-radius)] border-2 border-dashed border-brand-soft bg-surface-2/40 px-6 py-14 text-center"
          >
            <div class="flex h-12 w-12 items-center justify-center rounded-full bg-brand-soft text-brand-text">
              <icon-schedule class="h-5 w-5" />
            </div>
            <p class="schedule-subtitle mt-4 text-lg font-bold">
              {{ isAdminContext && activeAdminTab === 'user' && adminUserKeyword ? t('space.schedules.userSearchEmpty') : t('space.schedules.empty') }}
            </p>
          </div>

          <!-- 表格 -->
          <AppTableScroll v-else>
          <div class="overflow-x-auto">
            <table
              class="schedule-table w-full text-sm"
              :class="showOwnerColumn ? 'min-w-[1040px]' : 'min-w-[1080px]'"
            >
              <thead>
                <tr class="border-b border-border-c bg-surface-2">
                  <th class="schedule-th px-5 py-4 text-left text-xs font-medium uppercase tracking-wider">名称</th>
                  <th v-if="showOwnerColumn" class="schedule-th px-5 py-4 text-left text-xs font-medium uppercase tracking-wider">
                    {{ t('space.schedules.ownerColumn') }}
                  </th>
                  <th class="schedule-th px-5 py-4 text-left text-xs font-medium uppercase tracking-wider">频率</th>
                  <th class="schedule-th px-5 py-4 text-left text-xs font-medium uppercase tracking-wider">执行器</th>
                  <th class="schedule-th px-5 py-4 text-left text-xs font-medium uppercase tracking-wider">启用</th>
                  <th class="schedule-th px-5 py-4 text-left text-xs font-medium uppercase tracking-wider">上次执行</th>
                  <th class="schedule-th px-5 py-4 text-right text-xs font-medium uppercase tracking-wider whitespace-nowrap">运行次数</th>
                  <th class="schedule-th px-5 py-4 text-right text-xs font-medium uppercase tracking-wider">操作</th>
                </tr>
              </thead>
              <tbody>
                <template v-for="task in tasks" :key="task.id">
                  <!-- 任务行 -->
                  <tr
                    class="schedule-row border-b border-border-c transition hover:bg-surface-2"
                    :class="{ 'schedule-row-open': expandedRows[task.id] }"
                    @click="toggleExpand(task)"
                  >
                    <td class="px-5 py-4" :class="{ 'max-w-[220px]': showOwnerColumn }">
                      <div class="flex items-center gap-3">
                        <span class="schedule-type-icon grid h-9 w-9 shrink-0 place-items-center rounded-[var(--aicss-radius)]">
                          <component :is="typeIcon(task)" class="h-4 w-4" />
                        </span>
                        <div class="min-w-0">
                          <p class="truncate font-medium text-text">{{ task.name }}</p>
                          <p class="mt-0.5 truncate text-xs text-muted">{{ task.description }}</p>
                        </div>
                      </div>
                    </td>
                    <td v-if="showOwnerColumn" class="px-5 py-4">
                      <span
                        class="schedule-executor inline-flex whitespace-nowrap rounded-[var(--aicss-radius)] px-3 py-1 text-xs font-medium"
                        :class="task.owner_type === 'admin' ? 'schedule-executor-app' : 'schedule-executor-assistant'"
                      >
                        {{ ownerLabel(task) }}
                      </span>
                    </td>
                    <td class="px-5 py-4">
                      <span
                        class="schedule-pill inline-flex whitespace-nowrap rounded-[var(--aicss-radius)] px-3 py-1 text-xs font-medium"
                        :title="triggerLabel(task)"
                      >
                        <span class="block max-w-[130px] truncate">{{ triggerLabel(task) }}</span>
                      </span>
                    </td>
                    <td class="px-5 py-4">
                      <div class="flex flex-wrap items-center gap-2">
                        <span
                          class="schedule-executor inline-flex rounded-[var(--aicss-radius)] px-3 py-1 text-xs font-medium"
                          :class="task.task_type === 'app_execution' ? 'schedule-executor-app' : 'schedule-executor-assistant'"
                        >
                          {{ task.task_type === 'app_execution' ? t('space.schedules.executorApp') : t('space.schedules.executorAssistant') }}
                        </span>
                        <span
                          v-if="task.trigger_type === 'once'"
                          class="schedule-executor schedule-executor-once inline-flex rounded-[var(--aicss-radius)] px-3 py-1 text-xs font-medium"
                        >
                          {{ t('space.schedules.triggerOnce') }}
                        </span>
                        <span v-else class="schedule-cron whitespace-nowrap font-mono text-xs text-muted">{{ task.cron_expression }}</span>
                      </div>
                    </td>
                    <td class="px-5 py-4">
                      <button
                        type="button"
                        class="sd-switch"
                        :class="{ 'sd-switch-on': task.enabled }"
                        role="switch"
                        :aria-checked="task.enabled"
                        :aria-label="task.enabled ? t('space.schedules.enabledText') : t('space.schedules.disabledText')"
                        @click.stop="handleToggleEnabled(task, !task.enabled)"
                      >
                        <span class="sd-switch-dot"></span>
                      </button>
                    </td>
                    <td class="px-5 py-4">
                      <div class="flex flex-wrap items-center gap-1.5">
                        <span
                          class="schedule-status inline-flex rounded-[var(--aicss-radius)] px-2.5 py-0.5 text-xs font-medium"
                          :class="`schedule-status-${task.last_run_status || 'never'}`"
                        >
                          {{ getLastRunStatusText(task) }}
                        </span>
                        <span class="font-mono text-xs text-muted">{{ formatRunTime(task.last_run_at) }}</span>
                      </div>
                    </td>
                    <td class="schedule-count px-5 py-4 text-right font-mono text-sm text-text-2">{{ task.run_count }}</td>
                    <td class="px-5 py-4">
                      <div class="flex items-center justify-end gap-1" @click.stop>
                        <button
                          type="button"
                          class="schedule-action grid h-8 w-8 place-items-center rounded-[var(--aicss-radius)] text-muted transition hover:bg-brand hover:text-white"
                          :title="t('space.schedules.viewRuns')"
                          :aria-label="`${t('space.schedules.viewRuns')} ${task.name}`"
                          @click="openRuns(task)"
                        >
                          <icon-history class="h-4 w-4" />
                        </button>
                        <button
                          type="button"
                          class="schedule-action grid h-8 w-8 place-items-center rounded-[var(--aicss-radius)] text-muted transition hover:bg-brand hover:text-white"
                          :title="t('space.schedules.edit')"
                          :aria-label="`${t('space.schedules.edit')} ${task.name}`"
                          @click="openEditWizard(task)"
                        >
                          <icon-edit class="h-4 w-4" />
                        </button>
                        <button
                          type="button"
                          class="schedule-action grid h-8 w-8 place-items-center rounded-[var(--aicss-radius)] text-muted transition hover:bg-brand hover:text-white"
                          :title="t('space.schedules.runNow')"
                          :aria-label="`${t('space.schedules.runNow')} ${task.name}`"
                          :disabled="runNowLoadingIds.includes(task.id)"
                          :class="{ 'cursor-not-allowed opacity-50': runNowLoadingIds.includes(task.id) }"
                          @click="handleRunNow(task)"
                        >
                          <icon-loading
                            v-if="runNowLoadingIds.includes(task.id)"
                            class="h-4 w-4 animate-spin"
                          />
                          <icon-play-arrow v-else class="h-4 w-4" />
                        </button>
                        <button
                          type="button"
                          class="schedule-action grid h-8 w-8 place-items-center rounded-[var(--aicss-radius)] text-muted transition hover:bg-destructive hover:text-white"
                          :title="t('space.schedules.delete')"
                          :aria-label="`${t('space.schedules.delete')} ${task.name}`"
                          @click="handleDelete(task)"
                        >
                          <icon-delete class="h-4 w-4" />
                        </button>
                      </div>
                    </td>
                  </tr>

                  <!-- 展开行：运行记录 -->
                  <tr v-if="expandedRows[task.id]" class="bg-surface-2/60">
                    <td :colspan="showOwnerColumn ? 8 : 7" class="px-5 py-4">
                      <div class="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                        <div class="flex items-center gap-2 text-xs font-medium text-brand-text">
                          <icon-list class="h-4 w-4" />
                          最近运行记录
                        </div>
                        <div v-if="runsMap[task.id]" class="flex flex-wrap items-center gap-2 text-xs">
                          <span class="inline-flex rounded-[var(--aicss-radius)] bg-card px-2.5 py-1 text-muted">
                            共 {{ runsMap[task.id].length }} 次
                          </span>
                        </div>
                      </div>

                      <div v-if="runsLoading && !runsMap[task.id]" class="mt-3 flex animate-pulse items-center gap-3">
                        <div class="h-4 w-2/3 rounded bg-surface-2"></div>
                      </div>
                      <ul v-else-if="runsMap[task.id] && runsMap[task.id].length > 0" class="mt-3 space-y-2">
                        <li
                          v-for="run in runsMap[task.id]"
                          :key="run.id"
                          class="flex flex-wrap items-center gap-2 text-xs"
                        >
                          <span class="font-mono text-muted">{{ formatRunTime(run.started_at) }}</span>
                          <span class="schedule-status inline-flex rounded-[var(--aicss-radius)] px-2 py-0.5 font-medium" :class="`schedule-status-${run.status || 'never'}`">
                            {{ getRunStatusText(run.status) }}
                          </span>
                          <!-- 单行运行摘要：保留换行语义并截断，不把 Markdown 源码直接展示 -->
                          <div class="min-w-0 flex-1">
                            <PlainTextBlock
                              :content="run.result_summary || run.error_message || '-'"
                              :line-clamp="1"
                              class="text-muted"
                            />
                          </div>
                        </li>
                      </ul>
                      <p v-else class="mt-3 text-xs text-muted">{{ t('space.schedules.runsEmpty') }}</p>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          </AppTableScroll>

          <!-- 分页 -->
          <div
            v-if="total > pageSize"
            class="flex items-center justify-between flex-wrap gap-3 border-t border-border-c px-5 py-4"
          >
            <span class="text-xs text-muted">{{ t('space.schedules.total', { count: total }) }}</span>
            <AppPagination
              :show-total="false"
              :total="total"
              :current="page"
              :page-size="pageSize"
              @change="onPageChange"
              @page-size-change="onPageSizeChange"
            />
          </div>
        </div>
      </section>

      <!-- 页脚 -->
      <footer class="mt-8 border-t border-border-c pt-6">
        <p class="text-center text-xs text-muted">© 2026 钰见我 · 让每一次自动执行都准时发生</p>
      </footer>
    </div>

    <CreateScheduleWizard
      :visible="wizardVisible"
      :task="editingTask"
      @success="handleWizardSuccess"
      @cancel="handleWizardCancel"
    />
    <!-- 删除定时任务确认（进入回收站 + 选择销毁时间） -->
    <user-recycle-bin-delete-modal
      :visible="deleteTarget !== null"
      :title="t('space.schedules.deleteConfirmTitle')"
      :resource-name="deleteTarget?.name"
      :loading="deleteLoading"
      :hint="t('userRecycleBin.deleteHint')"
      @update:visible="(v) => !v && (deleteTarget = null)"
      @confirm="confirmDelete"
    >
      <p class="text-sm text-muted">
        {{ t('space.schedules.deleteConfirmContent') }}
      </p>
    </user-recycle-bin-delete-modal>
  </AppPageScroll>
</template>

<style scoped>
.schedule-page {
  height: 100%;
  background: var(--aicss-bg);
}

/* 衬线标题族 */
.schedule-kicker {
  font-family: var(--aicss-font-sans, inherit);
  letter-spacing: 0.14em;
}
.schedule-title,
.schedule-subtitle {
  font-family: Georgia, 'Songti SC', 'SimSun', serif;
  letter-spacing: -0.02em;
  color: var(--aicss-text);
}

/* 新建任务按钮 */
.schedule-create-btn {
  background: var(--aicss-accent);
}
.schedule-create-btn:hover {
  background: var(--aicss-accent-text);
}

/* 表头 */
.schedule-th {
  color: var(--aicss-muted);
  font-weight: 600;
}

/* 行 hover + 展开态 */
.schedule-row {
  cursor: pointer;
}
.schedule-row-open {
  background: var(--aicss-surface-2);
}

/* 名称图标块 */
.schedule-type-icon {
  background: var(--aicss-surface-2);
  color: var(--aicss-brand-text, var(--aicss-accent-text));
}

/* 频率 / 状态胶囊 */
.schedule-pill {
  background: var(--aicss-surface-2);
  color: var(--aicss-text-2);
}

/* 执行器徽标 */
.schedule-executor {
  background: var(--aicss-surface-2);
  color: var(--aicss-text-2);
}
.schedule-executor-app {
  background: var(--aicss-accent-soft);
  color: var(--aicss-brand-text, var(--aicss-accent-text));
}
.schedule-executor-assistant {
  background: var(--aicss-bg-subtle);
  color: var(--aicss-muted);
}
.schedule-executor-once {
  background: var(--aicss-accent-soft);
  color: var(--aicss-accent-text);
}

.schedule-cron {
  letter-spacing: 0;
}

/* 状态 */
.schedule-status-success {
  background: var(--aicss-accent-soft);
  color: var(--aicss-brand-text, var(--aicss-accent-text));
}
.schedule-status-failed {
  background: rgba(220, 38, 38, 0.1);
  color: #dc2626;
}
.schedule-status-running {
  background: var(--aicss-accent-soft);
  color: var(--aicss-brand-text, var(--aicss-accent-text));
}
.schedule-status-never {
  background: var(--aicss-bg-subtle);
  color: var(--aicss-muted);
}

.schedule-count {
  color: var(--aicss-text-2);
}

/* 操作图标 */
.schedule-action {
  background: transparent;
  border: none;
  cursor: pointer;
}
.schedule-action:hover {
  background: var(--aicss-accent);
  color: #fff;
}

/* 自绘启用开关（粉色主题，替代 Arco 蓝色 switch） */
.sd-switch {
  position: relative;
  display: inline-flex;
  align-items: center;
  width: 38px;
  height: 22px;
  padding: 0;
  border: 1px solid var(--aicss-border-strong);
  border-radius: 999px;
  background: var(--aicss-bg-subtle);
  cursor: pointer;
  transition:
    background 0.2s ease,
    border-color 0.2s ease;
}
.sd-switch-dot {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.2);
  transition: transform 0.2s ease;
}
.sd-switch-on {
  background: linear-gradient(135deg, var(--aicss-accent), #ff5c8d);
  border-color: transparent;
}
.sd-switch-on .sd-switch-dot {
  transform: translateX(16px);
}

/* 管理端「管理员任务 / 用户任务」分 tab 切换 */
.schedule-admin-tabs {
  display: inline-flex;
  gap: 4px;
  padding: 3px;
  border-radius: var(--aicss-radius);
  background: var(--aicss-bg-subtle);
  border: 1px solid var(--aicss-border);
}

.schedule-admin-tab {
  padding: 6px 14px;
  border: none;
  border-radius: calc(var(--aicss-radius) - 4px);
  background: transparent;
  color: var(--aicss-muted);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
  cursor: pointer;
  transition:
    background 0.15s ease,
    color 0.15s ease;
}

.schedule-admin-tab:hover {
  color: var(--aicss-text);
}

.schedule-admin-tab.is-active {
  background: var(--aicss-surface);
  color: var(--aicss-text);
  box-shadow: var(--aicss-shadow-card);
}

/* 管理端用户任务检索框：固定合理宽度，窄屏撑满 */
.schedule-user-search {
  width: 260px;
  max-width: 100%;
}

/* 管理端全局定时任务列表：紧凑单元格横向边距，让 8 列在常见宽度下尽量同屏 */
.schedule-page--admin .schedule-table th,
.schedule-page--admin .schedule-table td {
  padding-left: 12px;
  padding-right: 12px;
}
</style>
