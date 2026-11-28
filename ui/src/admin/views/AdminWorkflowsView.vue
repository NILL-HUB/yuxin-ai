<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import AdminPageHero from '@/admin/components/AdminPageHero.vue'
import AdminWorkflowCard from '@/admin/components/AdminWorkflowCard.vue'
import AdminWorkflowComponentsPanel from '@/admin/components/AdminWorkflowComponentsPanel.vue'
import AdminWorkflowToolbar from '@/admin/components/AdminWorkflowToolbar.vue'
import RecycleBinDeleteModal from '@/admin/components/RecycleBinDeleteModal.vue'
import ImportWorkflowModal from '@/admin/views/workflows/ImportWorkflowModal.vue'
import {
  approveWorkflowVersion,
  listWorkflowComponents,
  rejectWorkflowVersion,
  type WorkflowComponentCatalog,
  type WorkflowComponentItem,
} from '@/shared/services/admin-workflow-components'
import type { AdminWorkflowRecord, GetAdminWorkflowsRequest } from '@/shared/models/admin-workflow'
import {
  batchOfflineAdminWorkflows,
  batchPublishAdminWorkflows,
  createAdminWorkflow,
  deleteAdminWorkflow,
  exportAdminWorkflow,
  listAdminWorkflows,
  offlineAdminWorkflow,
} from '@/shared/services/admin-workflows'
import { getErrorMessage } from '@/shared/utils/error'
import { formatNaiveUtcIso } from '@/shared/utils/time-formatter'
import { relativeTimeLabel } from '@/admin/utils/relative-time'
import AppPagination from '@/shared/components/AppPagination.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'

type WorkflowPaginator = {
  total_record: number
  total_page: number
  current_page: number
  page_size: number
}

type CreateWorkflowForm = {
  name: string
  description: string
  icon: string
  tool_call_name: string
}

/**
 * 后台工作流管理页，负责列表查询、创建、删除与跳转编辑器。
 */
const router = useRouter()
const route = useRoute()
const { t } = useI18n()

const loading = ref(false)
const saving = ref(false)
const batchLoading = ref(false)
const workflows = ref<AdminWorkflowRecord[]>([])
const paginator = ref<WorkflowPaginator>({
  total_record: 0,
  total_page: 0,
  current_page: 1,
  page_size: 20,
})
const filters = ref<GetAdminWorkflowsRequest>({
  search: '',
  status: '',
  current_page: 1,
  page_size: 20,
})
const showCreateModal = ref(false)
const createForm = ref<CreateWorkflowForm>({ name: '', description: '', icon: '', tool_call_name: '' })
const toolCallNameError = ref('')
const TOOL_CALL_NAME_PATTERN = /^[A-Za-z_][A-Za-z0-9_]*$/
const selectedIds = ref<Set<string>>(new Set())
const showImportModal = ref(false)
const exportingId = ref<string | null>(null)
const allSelected = computed(() => {
  const selectable = workflows.value.filter((w) => !w.is_system)
  return selectable.length > 0 && selectable.every((w) => selectedIds.value.has(w.id))
})
const selectedCount = computed(() => selectedIds.value.size)

const hasActiveFilters = computed(() => Boolean(filters.value.search || filters.value.status))
const emptyDescription = computed(() => {
  return hasActiveFilters.value
    ? t('admin.workflowsAdmin.emptyFiltered')
    : t('admin.workflowsAdmin.empty')
})

/**
 * 拉取后台工作流列表并同步分页状态。
 */
const loadWorkflows = async () => {
  loading.value = true
  try {
    const result = await listAdminWorkflows({ ...filters.value })
    workflows.value = result.list
    paginator.value = result.paginator
    void loadPublishedTotal()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.workflowsAdmin.loadFailed')))
  } finally {
    loading.value = false
  }
}
const { page: listPage, pageSize: listPageSize } = paginationFromState(filters)
const listTotal = computed(() => paginator.value.total_record)
const { onPageChange, onPageSizeChange } = usePagination({
  page: listPage,
  pageSize: listPageSize,
  total: listTotal,
  reload: () => {
    clearSelection()
    return loadWorkflows()
  },
})

/**
 * 搜索条件变化后刷新列表，并回到第一页。
 */
const handleSearchChange = async (value: string) => {
  filters.value.search = value
  filters.value.current_page = 1
  await loadWorkflows()
}

/**
 * 状态筛选变化后刷新列表，并回到第一页。
 */
const handleStatusChange = async (value: string) => {
  filters.value.status = value
  filters.value.current_page = 1
  await loadWorkflows()
}

/**
 * 跳转到后台工作流编辑器。
 */
const handleEdit = async (workflowId: string) => {
  await router.push({ name: 'admin-workflow-edit', params: { workflow_id: workflowId } })
}

/**
 * 跳转到只读工作流预览视图。
 */
const handlePreview = async (workflowId: string) => {
  await router.push({ name: 'admin-store-workflows-preview', params: { workflow_id: workflowId } })
}

/**
 * 打开创建工作流弹窗。
 */
const openCreateModal = () => {
  createForm.value = { name: '', description: '', icon: '', tool_call_name: '' }
  toolCallNameError.value = ''
  showCreateModal.value = true
}

/**
 * 打开导入工作流弹窗。
 */
const openImportModal = () => {
  showImportModal.value = true
}

/**
 * 触发浏览器下载 JSON 文件。
 */
const downloadJsonFile = (filename: string, data: unknown) => {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
}

/**
 * 导出指定工作流为 JSON 文件并触发下载。
 */
const handleExport = async (workflow: AdminWorkflowRecord) => {
  if (exportingId.value) return
  exportingId.value = workflow.id
  try {
    const data = await exportAdminWorkflow(workflow.id, false)
    const safeName = (workflow.name || workflow.id || 'workflow').replace(/[^\w.-]+/g, '_')
    downloadJsonFile(`${safeName}.json`, data)
    Message.success(t('admin.workflowsAdmin.export.success'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.workflowsAdmin.export.failed')))
  } finally {
    exportingId.value = null
  }
}

/**
 * 校验 tool_call_name 格式，失焦与提交时复用。
 */
const validateToolCallName = () => {
  const value = createForm.value.tool_call_name?.trim() || ''
  if (!value) {
    toolCallNameError.value = t('admin.workflowsAdmin.toolCallNameRequired')
    return false
  }
  if (!TOOL_CALL_NAME_PATTERN.test(value)) {
    toolCallNameError.value = t('admin.workflowsAdmin.toolCallNameInvalid')
    return false
  }
  toolCallNameError.value = ''
  return true
}

/**
 * 提交创建工作流，成功后跳转到编辑器。
 */
const submitCreate = async () => {
  if (!createForm.value.name?.trim()) {
    Message.warning(t('admin.workflowsAdmin.nameRequired'))
    return false
  }
  if (!validateToolCallName()) {
    return false
  }
  saving.value = true
  try {
    const workflow = await createAdminWorkflow({
      name: createForm.value.name,
      description: createForm.value.description,
      icon: createForm.value.icon || 'https://placehold.co/100x100/png?text=WF',
      tool_call_name: createForm.value.tool_call_name.trim(),
    })
    Message.success(t('admin.workflowsAdmin.createSuccess'))
    showCreateModal.value = false
    await router.push({
      name: 'admin-workflow-edit',
      params: { workflow_id: workflow.id },
    })
    return true
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.workflowsAdmin.createFailed')))
    return false
  } finally {
    saving.value = false
  }
}

/**
 * 删除后台工作流（进入回收站：打开确认弹窗，选择留存天数）。
 */
const deleteTarget = ref<AdminWorkflowRecord | null>(null)
const deleteLoading = ref(false)

const handleDelete = (workflow: AdminWorkflowRecord) => {
  deleteTarget.value = workflow
  deleteLoading.value = false
}

const handleDeleteVisibleChange = (visible: boolean) => {
  if (!visible) deleteTarget.value = null
}

const confirmDelete = async (retentionDays: number) => {
  if (!deleteTarget.value) return
  deleteLoading.value = true
  try {
    await deleteAdminWorkflow(deleteTarget.value.id, retentionDays)
    Message.success(t('admin.workflowsAdmin.deleteSuccess'))
    deleteTarget.value = null
    await loadWorkflows()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.workflowsAdmin.deleteFailed')))
  } finally {
    deleteLoading.value = false
  }
}

/**
 * 下架单条工作流，成功后刷新列表。
 */
const handleOffline = (workflow: AdminWorkflowRecord) => {
  Modal.warning({
    title: t('admin.workflowsAdmin.actions.offline'),
    content: t('admin.workflowsAdmin.deleteContent', { name: workflow.name }),
    hideCancel: false,
    onOk: async () => {
      try {
        await offlineAdminWorkflow(workflow.id)
        Message.success(t('admin.workflowsAdmin.offlineSuccess', { name: workflow.name }))
      } catch (error) {
        Message.error(getErrorMessage(error, t('admin.workflowsAdmin.offlineFailed')))
      } finally {
        void loadWorkflows()
      }
    },
  })
}

/**
 * 切换单个工作流选择状态。
 */
const toggleSelect = (workflowId: string) => {
  const next = new Set(selectedIds.value)
  if (next.has(workflowId)) {
    next.delete(workflowId)
  } else {
    next.add(workflowId)
  }
  selectedIds.value = next
}

/**
 * 全选/取消全选当前页工作流。
 */
const toggleSelectAll = () => {
  if (allSelected.value) {
    selectedIds.value = new Set()
  } else {
    // 系统内置工作流不可选：批量下架/删除对它们必然失败，源头就不给勾选
    selectedIds.value = new Set(
      workflows.value.filter((w) => !w.is_system).map((w) => w.id),
    )
  }
}

const clearSelection = () => {
  selectedIds.value = new Set()
}

/**
 * 批量发布选中的工作流。
 */
const handleBatchPublish = () => {
  if (selectedCount.value === 0) {
    Message.info(t('admin.workflowsAdmin.batch.noSelection'))
    return
  }
  Modal.warning({
    title: t('admin.workflowsAdmin.batch.publishTitle'),
    content: t('admin.workflowsAdmin.batch.publishContent', { count: selectedCount.value }),
    hideCancel: false,
    onOk: async () => {
      batchLoading.value = true
      try {
        const result = await batchPublishAdminWorkflows(Array.from(selectedIds.value))
        const okCount = result.succeeded.length
        const failCount = result.failed.length
        if (failCount === 0) {
          Message.success(t('admin.workflowsAdmin.batch.publishSuccess', { count: okCount }))
        } else {
          Message.warning(
            t('admin.workflowsAdmin.batch.partialSuccess', { ok: okCount, fail: failCount }),
          )
        }
        clearSelection()
        await loadWorkflows()
      } catch (error) {
        Message.error(getErrorMessage(error, t('admin.workflowsAdmin.batch.publishFailed')))
      } finally {
        batchLoading.value = false
      }
    },
  })
}

/**
 * 批量下架选中的工作流。
 */
const handleBatchOffline = () => {
  if (selectedCount.value === 0) {
    Message.info(t('admin.workflowsAdmin.batch.noSelection'))
    return
  }
  Modal.warning({
    title: t('admin.workflowsAdmin.batch.offlineTitle'),
    content: t('admin.workflowsAdmin.batch.offlineContent', { count: selectedCount.value }),
    hideCancel: false,
    onOk: async () => {
      batchLoading.value = true
      try {
        const result = await batchOfflineAdminWorkflows(Array.from(selectedIds.value))
        const okCount = result.succeeded.length
        const failCount = result.failed.length
        if (failCount === 0) {
          Message.success(t('admin.workflowsAdmin.batch.offlineSuccess', { count: okCount }))
        } else {
          Message.warning(
            t('admin.workflowsAdmin.batch.partialSuccess', { ok: okCount, fail: failCount }),
          )
        }
        clearSelection()
        await loadWorkflows()
      } catch (error) {
        Message.error(getErrorMessage(error, t('admin.workflowsAdmin.batch.offlineFailed')))
      } finally {
        batchLoading.value = false
      }
    },
  })
}

// ── 视图切换：「编排」与「组件库」同属工作流板块（2026-11-27 合并） ──
type WorkflowView = 'orchestration' | 'components'

const view = ref<WorkflowView>(
  route.query.view === 'components' ? 'components' : 'orchestration',
)
watch(
  () => route.query.view,
  (value) => {
    view.value = value === 'components' ? 'components' : 'orchestration'
  },
)

const catalog = ref<WorkflowComponentCatalog | null>(null)
const catalogLoading = ref(false)
const actingVersion = ref('')
const publishedTotal = ref(0)

/** 组件目录按 workflow id 索引：编排列表用它展示「调用/待审」角标。 */
const componentById = computed(() => {
  const map = new Map<string, WorkflowComponentItem>()
  for (const item of catalog.value?.items || []) map.set(item.id, item)
  return map
})

const componentOf = (workflowId: string): WorkflowComponentItem | null =>
  componentById.value.get(workflowId) || null

/** 卡片内组件指标：最近一次调用（相对时间，悬停显示绝对时间）。 */
const lastCalledLabel = (item: WorkflowComponentItem | null): string => {
  if (!item) return ''
  return item.last_called_at
    ? t('admin.workflowComponents.lastCalled', {
        time: relativeTimeLabel(item.last_called_at, t),
      })
    : t('admin.workflowComponents.neverCalled')
}

const lastCalledTitle = (item: WorkflowComponentItem | null): string | undefined =>
  item?.last_called_at ? formatNaiveUtcIso(item.last_called_at) : undefined

const loadCatalog = async () => {
  catalogLoading.value = true
  try {
    const resp = await listWorkflowComponents(30)
    catalog.value = resp.data
  } catch {
    catalog.value = null
  } finally {
    catalogLoading.value = false
  }
}

const loadPublishedTotal = async () => {
  try {
    const result = await listAdminWorkflows({
      search: '',
      status: 'published',
      current_page: 1,
      page_size: 1,
    })
    publishedTotal.value = result.paginator.total_record
  } catch {
    publishedTotal.value = 0
  }
}

const switchView = (next: WorkflowView) => {
  if (view.value === next) return
  view.value = next
  const query = { ...route.query }
  if (next === 'components') query.view = 'components'
  else delete query.view
  void router.replace({ query })
  if (next === 'components' && !catalog.value) void loadCatalog()
}

const reviewVersion = async (
  workflowId: string,
  versionId: string,
  action: 'approve' | 'reject',
) => {
  actingVersion.value = `${action}:${versionId}`
  try {
    if (action === 'approve') {
      await approveWorkflowVersion(workflowId, versionId)
      Message.success(t('admin.workflowComponents.approved'))
    } else {
      await rejectWorkflowVersion(workflowId, versionId)
      Message.success(t('admin.workflowComponents.rejected'))
    }
    await Promise.all([loadCatalog(), loadWorkflows()])
  } catch {
    Message.error(t('admin.workflowComponents.actionFailed'))
  } finally {
    actingVersion.value = ''
  }
}

onMounted(() => {
  void loadWorkflows()
  void loadCatalog()
})
</script>

<template>
  <section class="wf-page">
    <AdminPageHero
      :kicker="t('admin.workflowsAdmin.heroKicker')"
      :title="t('admin.workflowsAdmin.heroTitle')"
      :description="t('admin.workflowsAdmin.heroDescription')"
    >
      <template #actions>
        <a-button @click="openImportModal">
          <template #icon>
            <icon-upload />
          </template>
          {{ t('admin.workflowsAdmin.import.button') }}
        </a-button>
        <a-button type="primary" @click="openCreateModal">
          <template #icon>
            <icon-plus />
          </template>
          {{ t('admin.workflowsAdmin.createButton') }}
        </a-button>
      </template>
    </AdminPageHero>

    <div class="wf-tabs">
      <button
        type="button"
        :class="{ 'is-on': view === 'orchestration' }"
        @click="switchView('orchestration')"
      >
        {{ t('admin.workflowsAdmin.tabs.orchestration') }}
      </button>
      <button
        type="button"
        :class="{ 'is-on': view === 'components' }"
        @click="switchView('components')"
      >
        {{ t('admin.workflowsAdmin.tabs.components') }}
      </button>
    </div>

    <div class="wf-stats">
      <span class="wf-stat">
        <strong>{{ paginator.total_record }}</strong>
        {{ t('admin.workflowsAdmin.stats.workflows') }}
      </span>
      <span class="wf-stat">
        <strong>{{ publishedTotal }}</strong>
        {{ t('admin.workflowsAdmin.stats.published') }}
      </span>
      <span class="wf-stat">
        <strong>{{ catalog?.totals.calls ?? 0 }}</strong>
        {{ t('admin.workflowsAdmin.stats.calls') }}
      </span>
    </div>

    <!-- 编排视图：列表 / 批量 / 分页（原「工作流编排」板块） -->
    <div v-show="view === 'orchestration'" class="wf-view">
    <a-alert type="info" :show-icon="true">
      {{ t('admin.storeOps.storeHint') }}
    </a-alert>

    <AdminWorkflowToolbar
      :search="filters.search"
      :status="filters.status"
      :loading="loading"
      @update:search="handleSearchChange"
      @update:status="handleStatusChange"
      @refresh="loadWorkflows"
    />

    <!-- 批量操作工具条 -->
    <div
      v-if="workflows.length"
      class="flex flex-wrap items-center gap-3 rounded-xl border border-slate-200 bg-white p-3 shadow-sm"
    >
      <a-checkbox :model-value="allSelected" @change="toggleSelectAll">
        {{ t('admin.workflowsAdmin.batch.selectAll') }}
      </a-checkbox>
      <span class="text-xs text-slate-400">
        {{ t('admin.workflowsAdmin.batch.selected', { count: selectedCount }) }}
      </span>
      <div class="ml-auto flex flex-wrap gap-2">
        <a-button
          size="small"
          type="primary"
          :loading="batchLoading"
          :disabled="selectedCount === 0"
          @click="handleBatchPublish"
        >
          {{ t('admin.workflowsAdmin.batch.publish') }}
        </a-button>
        <a-button
          size="small"
          status="warning"
          :loading="batchLoading"
          :disabled="selectedCount === 0"
          @click="handleBatchOffline"
        >
          {{ t('admin.workflowsAdmin.batch.offline') }}
        </a-button>
        <a-button
          v-if="selectedCount > 0"
          size="small"
          :disabled="batchLoading"
          @click="clearSelection"
        >
          {{ t('admin.workflowsAdmin.batch.clearSelection') }}
        </a-button>
      </div>
    </div>

    <section v-if="workflows.length" class="grid gap-4 xl:grid-cols-2">
      <div v-for="workflow in workflows" :key="workflow.id" class="wf-item">
        <div
          class="flex items-start gap-3"
          :class="{
            'rounded-xl ring-2 ring-blue-400': selectedIds.has(workflow.id),
          }"
        >
          <a-checkbox
            :model-value="selectedIds.has(workflow.id)"
            :disabled="workflow.is_system"
            :title="workflow.is_system ? t('admin.workflowsAdmin.systemLockHint') : undefined"
            class="mt-5 shrink-0"
            @change="toggleSelect(workflow.id)"
          />
          <AdminWorkflowCard
            class="flex-1"
            :workflow="workflow"
            :can-update="true"
            :can-delete="true"
            @edit="handleEdit"
            @preview="handlePreview"
            @delete="handleDelete"
            @offline="handleOffline"
            @export="handleExport"
          >
            <!-- 卡片内组件指标：调用 / 成功率 / 最近调用 / 待审版本 -->
            <template v-if="componentOf(workflow.id)" #meta>
              <div class="wf-component-badge">
                <span>
                  {{ t('admin.workflowComponents.calls', { count: componentOf(workflow.id)?.calls ?? 0 }) }}
                </span>
                <span>·</span>
                <span>
                  {{ t('admin.workflowComponents.successRate', {
                    rate: Math.round((componentOf(workflow.id)?.success_rate ?? 0) * 100),
                  }) }}
                </span>
                <span>·</span>
                <span :title="lastCalledTitle(componentOf(workflow.id))">
                  {{ lastCalledLabel(componentOf(workflow.id)) }}
                </span>
                <template v-if="(componentOf(workflow.id)?.pending_versions.length ?? 0) > 0">
                  <span>·</span>
                  <span class="is-warn">
                    {{ t('admin.workflowComponents.pendingVersions', {
                      count: componentOf(workflow.id)?.pending_versions.length ?? 0,
                    }) }}
                  </span>
                </template>
              </div>
            </template>
          </AdminWorkflowCard>
        </div>
      </div>
    </section>

    <section
      v-else
      class="rounded-xl border border-dashed border-slate-300 bg-white px-6 py-12 text-center"
    >
      <h2 class="text-lg font-medium text-slate-900">{{ t('admin.workflowsAdmin.emptyTitle') }}</h2>
      <p class="mt-2 text-sm text-slate-500">{{ emptyDescription }}</p>
    </section>

    <div v-if="workflows.length" class="flex items-center justify-between">
      <span class="text-xs text-slate-400">
        {{ t('admin.workflowsAdmin.total', { count: paginator.total_record }) }}
      </span>
      <AppPagination
        :show-total="false"
        :total="paginator.total_record"
        :current="filters.current_page"
        :page-size="filters.page_size"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
    </div>
    </div>

    <!-- 组件库视图：契约 / 待审版本 / 调用统计（原「工作流组件」板块） -->
    <AdminWorkflowComponentsPanel
      v-if="view === 'components'"
      :catalog="catalog"
      :loading="catalogLoading"
      :acting="actingVersion"
      @review="reviewVersion"
      @refresh="loadCatalog"
    />

    <!-- 创建工作流弹窗 -->
    <a-modal
      v-model:visible="showCreateModal"
      :title="t('admin.workflowsAdmin.createButton')"
      :ok-loading="saving"
      :mask-closable="false"
      @before-ok="submitCreate"
    >
      <a-form :model="createForm" layout="vertical">
        <a-form-item :label="t('admin.workflowsAdmin.formName')" field="name" required>
          <a-input v-model="createForm.name" :placeholder="t('admin.workflowsAdmin.namePlaceholder')" />
        </a-form-item>
        <a-form-item
          :label="t('admin.workflowsAdmin.toolCallName')"
          field="tool_call_name"
          required
          :validate-status="toolCallNameError ? 'error' : undefined"
          :help="toolCallNameError"
        >
          <a-input
            v-model="createForm.tool_call_name"
            :placeholder="t('admin.workflowsAdmin.toolCallNamePlaceholder')"
            @blur="validateToolCallName"
          />
        </a-form-item>
        <a-form-item :label="t('admin.workflowsAdmin.formDescription')" field="description">
          <a-textarea
            v-model="createForm.description"
            :placeholder="t('admin.workflowsAdmin.descriptionPlaceholder')"
            :auto-size="{ minRows: 2, maxRows: 6 }"
          />
        </a-form-item>
      </a-form>
    </a-modal>

    <ImportWorkflowModal
      v-model:visible="showImportModal"
      api-mode="admin"
      :callback="loadWorkflows"
    />

    <!-- 删除工作流确认弹窗（进入回收站 + 选择留存天数） -->
    <RecycleBinDeleteModal
      :visible="deleteTarget !== null"
      :title="t('admin.workflowsAdmin.deleteTitle')"
      :resource-name="deleteTarget?.name"
      :loading="deleteLoading"
      @update:visible="handleDeleteVisibleChange"
      @confirm="confirmDelete"
    >
      <p class="text-sm text-slate-500">
        {{ deleteTarget ? t('admin.workflowsAdmin.deleteContent', { name: deleteTarget.name }) : '' }}
      </p>
    </RecycleBinDeleteModal>
  </section>
</template>

<style scoped>
.wf-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
/* 视图切换：与成本面板 / 工具目录保持同一胶囊样式 */
.wf-tabs {
  display: inline-flex;
  align-self: flex-start;
  gap: 2px;
  padding: 3px;
  border-radius: 999px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface-2);
}
.wf-tabs button {
  height: 30px;
  padding: 0 18px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--aicss-muted);
  font: inherit;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: color 0.15s ease, background 0.15s ease;
}
.wf-tabs button:hover {
  color: var(--aicss-text);
}
.wf-tabs button.is-on {
  background: var(--aicss-surface);
  color: var(--aicss-accent-text);
}
.wf-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
.wf-stat {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  padding: 8px 12px;
  border-radius: 12px;
  border: 1px solid var(--aicss-border);
  background: var(--aicss-surface);
  font-size: 12px;
  color: var(--aicss-muted);
}
.wf-stat strong {
  font-size: 16px;
  font-weight: 800;
  color: var(--aicss-text);
  font-variant-numeric: tabular-nums;
}
.wf-view {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.wf-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.wf-component-badge {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--aicss-subtle);
}
.wf-component-badge .is-warn {
  color: var(--aicss-warning);
}
</style>
