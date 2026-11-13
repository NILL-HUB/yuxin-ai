<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Message, Modal } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import {
  type AdminAppRecord,
  batchDeleteAdminApps,
  batchOfflineAdminApps,
  createAdminApp,
  deleteAdminApp,
  exportAdminApp,
  importAdminApp,
  listAdminApps,
  updateAdminAppBasicInfo,
} from '@/admin/services/admin-apps'
import RecycleBinDeleteModal from '@/admin/components/RecycleBinDeleteModal.vue'
import { useAdminStore } from '@/shared/stores/admin'
import { getErrorMessage } from '@/shared/utils/error'
import AppPagination from '@/shared/components/AppPagination.vue'
import { paginationFromState, usePagination } from '@/shared/hooks/use-pagination'

const router = useRouter()
const adminStore = useAdminStore()
const { t } = useI18n()

const loading = ref(false)
const saving = ref(false)
const creating = ref(false)
const batchLoading = ref(false)
const apps = ref<AdminAppRecord[]>([])
const total = ref(0)
const filters = ref({
  current_page: 1,
  page_size: 20,
  search: '',
  status: '',
})
const keyword = ref('')
const selectedIds = ref<Set<string>>(new Set())
const allSelected = computed(() => {
  const selectable = apps.value.filter((a) => !a.is_system)
  return selectable.length > 0 && selectable.every((a) => selectedIds.value.has(a.id))
})
const selectedCount = computed(() => selectedIds.value.size)

const modalVisible = ref(false)
const createModalVisible = ref(false)
const editingApp = ref<AdminAppRecord | null>(null)
const form = ref({ name: '', description: '', icon: '' })
const createForm = ref({ name: '', description: '', icon: '' })

const canUpdate = computed(() => adminStore.hasPermission('app:update'))
const canCreate = computed(() => adminStore.hasPermission('app:create'))
const canDelete = computed(() => adminStore.hasPermission('app:delete'))
const hasActiveFilters = computed(() => Boolean(filters.value.search))
const emptyDescription = computed(() => {
  return hasActiveFilters.value
    ? t('admin.apps.emptyFiltered')
    : t('admin.apps.empty')
})

/**
 * 拉取后台应用分页列表。
 */
const loadApps = async () => {
  loading.value = true
  try {
    const result = await listAdminApps({
      current_page: filters.value.current_page,
      page_size: filters.value.page_size,
      search: filters.value.search.trim(),
      status: filters.value.status,
    })
    apps.value = result.list || []
    total.value = result.paginator?.total_record || 0
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.apps.loadFailed')))
  } finally {
    loading.value = false
  }
}

/**
 * 关键字搜索：回到第一页并刷新。
 */
const { page: listPage, pageSize: listPageSize } = paginationFromState(filters)
const { onPageChange, onPageSizeChange } = usePagination({
  page: listPage,
  pageSize: listPageSize,
  total,
  reload: loadApps,
})

const handleSearch = async (value: string) => {
  const nextValue = String(value ?? '')
  keyword.value = nextValue
  // 回车与放大镜可能同时触发 search / press-enter：同一关键词请求进行中时去重，
  // 避免一次回车打两次列表接口。
  if (loading.value && filters.value.search === nextValue) return
  filters.value.search = nextValue
  filters.value.current_page = 1
  await loadApps()
}

/**
 * 状态筛选变化后刷新列表，并回到第一页。
 */
const handleStatusChange = async (
  value:
    | string
    | number
    | boolean
    | Record<string, unknown>
    | (string | number | boolean | Record<string, unknown>)[],
) => {
  filters.value.status = value as string
  filters.value.current_page = 1
  await loadApps()
}

/**
 * 跳转到应用编辑页查看详情。
 */
const handleViewDetail = async (app: AdminAppRecord) => {
  await router.push({ name: 'admin-app-edit', params: { app_id: app.id } })
}

/**
 * 打开编辑基本信息弹窗。
 */
const openEditBasic = (app: AdminAppRecord) => {
  editingApp.value = app
  form.value = {
    name: app.name || '',
    description: app.description || '',
    icon: app.icon || '',
  }
  modalVisible.value = true
}

/**
 * 提交基本信息编辑。
 */
const submitEditBasic = async () => {
  if (!editingApp.value) return
  saving.value = true
  try {
    await updateAdminAppBasicInfo(editingApp.value.id, { ...form.value })
    Message.success(t('admin.apps.saveSuccess'))
    modalVisible.value = false
    await loadApps()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.apps.saveFailed')))
  } finally {
    saving.value = false
  }
}

/**
 * 打开创建应用弹窗。
 */
const openCreateModal = () => {
  createForm.value = { name: '', description: '', icon: '' }
  createModalVisible.value = true
}

/**
 * 提交创建应用，成功后跳转到编辑器。
 */
const submitCreate = async () => {
  if (!createForm.value.name?.trim()) {
    Message.warning(t('admin.apps.nameRequired'))
    return
  }
  creating.value = true
  try {
    const app = await createAdminApp({
      name: createForm.value.name,
      description: createForm.value.description,
      icon: createForm.value.icon || 'https://placehold.co/100x100/png?text=APP',
    })
    Message.success(t('admin.apps.createSuccess'))
    createModalVisible.value = false
    await router.push({ name: 'admin-app-edit', params: { app_id: app.id } })
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.apps.createFailed')))
  } finally {
    creating.value = false
  }
}

const importVisible = ref(false)
const importLoading = ref(false)
const importFile = ref<File | null>(null)
const importOverwrite = ref(false)

const openImportModal = () => {
  importFile.value = null
  importOverwrite.value = false
  importVisible.value = true
}

const handleImportFileChange = (event: Event) => {
  const target = event.target as HTMLInputElement
  importFile.value = target.files?.[0] || null
}

const submitImport = async () => {
  if (!importFile.value) {
    Message.warning(t('admin.apps.importFileRequired'))
    return
  }
  importLoading.value = true
  try {
    const raw = await importFile.value.text()
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') {
      throw new Error(t('admin.apps.importInvalidJson'))
    }
    await importAdminApp(parsed as Record<string, unknown>, importOverwrite.value)
    Message.success(t('admin.apps.importSuccess'))
    importVisible.value = false
    await loadApps()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.apps.importFailed')))
  } finally {
    importLoading.value = false
  }
}

const downloadJsonFile = (filename: string, data: unknown) => {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

const handleExport = async (app: AdminAppRecord) => {
  try {
    const res = await exportAdminApp(app.id)
    const safeName = (app.name || 'app').replace(/[\\/:*?"<>|]/g, '_')
    downloadJsonFile(`${safeName}.json`, res.data)
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.apps.exportFailed')))
  }
}

/**
 * 删除后台应用（进入回收站：打开确认弹窗，选择留存天数）。
 */
const deleteTarget = ref<AdminAppRecord | null>(null)
const deleteLoading = ref(false)

const handleDelete = (app: AdminAppRecord) => {
  deleteTarget.value = app
  deleteLoading.value = false
}

const handleDeleteVisibleChange = (visible: boolean) => {
  if (!visible) deleteTarget.value = null
}

const confirmDelete = async (retentionDays: number) => {
  if (!deleteTarget.value) return
  deleteLoading.value = true
  try {
    await deleteAdminApp(deleteTarget.value.id, retentionDays)
    Message.success(t('admin.apps.deleteSuccess'))
    deleteTarget.value = null
    await loadApps()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.apps.deleteFailed')))
  } finally {
    deleteLoading.value = false
  }
}

/**
 * 切换单个应用选择状态。
 */
const toggleSelect = (appId: string) => {
  const next = new Set(selectedIds.value)
  if (next.has(appId)) {
    next.delete(appId)
  } else {
    next.add(appId)
  }
  selectedIds.value = next
}

/**
 * 全选/取消全选当前页应用。
 */
const toggleSelectAll = () => {
  if (allSelected.value) {
    selectedIds.value = new Set()
  } else {
    // 系统内置应用不可选：批量下架/删除对它们必然失败，源头就不给勾选
    selectedIds.value = new Set(
      apps.value.filter((a) => !a.is_system).map((a) => a.id),
    )
  }
}

const clearSelection = () => {
  selectedIds.value = new Set()
}

/**
 * 批量下架选中的应用。
 */
const handleBatchOffline = () => {
  if (selectedCount.value === 0) {
    Message.info(t('admin.apps.batch.noSelection'))
    return
  }
  Modal.warning({
    title: t('admin.apps.batch.offlineTitle'),
    content: t('admin.apps.batch.offlineContent', { count: selectedCount.value }),
    hideCancel: false,
    onOk: async () => {
      batchLoading.value = true
      try {
        const result = await batchOfflineAdminApps(Array.from(selectedIds.value))
        const okCount = result.succeeded.length
        const failCount = result.failed.length
        if (failCount === 0) {
          Message.success(t('admin.apps.batch.offlineSuccess', { count: okCount }))
        } else {
          Message.warning(
            t('admin.apps.batch.partialSuccess', { ok: okCount, fail: failCount }),
          )
        }
        clearSelection()
        await loadApps()
      } catch (error) {
        Message.error(getErrorMessage(error, t('admin.apps.batch.offlineFailed')))
      } finally {
        batchLoading.value = false
      }
    },
  })
}

/**
 * 批量删除选中的应用（逐个进入回收站：打开确认弹窗，选择留存天数）。
 */
const batchDeleteVisible = ref(false)
const batchDeleting = ref(false)

const handleBatchDelete = () => {
  if (selectedCount.value === 0) {
    Message.info(t('admin.apps.batch.noSelection'))
    return
  }
  batchDeleteVisible.value = true
  batchDeleting.value = false
}

const confirmBatchDelete = async (retentionDays: number) => {
  batchDeleting.value = true
  try {
    const result = await batchDeleteAdminApps(Array.from(selectedIds.value), retentionDays)
    const okCount = result.succeeded.length
    const failCount = result.failed.length
    if (failCount === 0) {
      Message.success(t('admin.apps.batch.deleteSuccess', { count: okCount }))
    } else {
      Message.warning(
        t('admin.apps.batch.partialSuccess', { ok: okCount, fail: failCount }),
      )
    }
    batchDeleteVisible.value = false
    clearSelection()
    await loadApps()
  } catch (error) {
    Message.error(getErrorMessage(error, t('admin.apps.batch.deleteFailed')))
  } finally {
    batchDeleting.value = false
  }
}

const formatTimestamp = (timestamp?: number) => {
  return timestamp ? new Date(timestamp * 1000).toLocaleString() : '-'
}

const statusLabel = (status?: string) => {
  if (!status) return '-'
  const key = `admin.apps.statusLabels.${status}`
  const label = t(key)
  return label === key ? status : label
}

const statusColor = (status?: string) => {
  return (
    ({ draft: 'gray', published: 'green', offline: 'red' } as Record<string, string>)[
      status || ''
    ] || 'gray'
  )
}

const riskColor = (risk?: string) =>
  ({ safe: 'green', low: 'green', medium: 'orange', high: 'red' } as Record<string, string>)[
    risk || ''
  ] || 'gray'

const isImageUrl = (icon?: string) => {
  return Boolean(icon && (icon.startsWith('http') || icon.startsWith('/')))
}

onMounted(() => {
  void loadApps()
})
</script>

<template>
  <section class="space-y-6 p-6">
    <header class="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 class="text-2xl font-semibold text-gray-900">{{ t('admin.apps.title') }}</h1>
        <p class="mt-1 text-sm text-gray-500">{{ t('admin.apps.description') }}</p>
      </div>
      <div class="flex items-center gap-2">
        <a-button @click="openImportModal">
          {{ t('admin.apps.importButton') }}
        </a-button>
        <a-button v-if="canCreate" type="primary" @click="openCreateModal">
          <template #icon>
            <icon-plus />
          </template>
          {{ t('admin.apps.createButton') }}
        </a-button>
      </div>
    </header>

    <!-- 搜索栏 -->
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex flex-wrap items-center gap-3">
        <a-input-search
          v-model="keyword"
          :placeholder="t('admin.apps.searchPlaceholder')"
          allow-clear
          style="max-width: 360px"
          @search="handleSearch"
          @press-enter="handleSearch(keyword)"
        />
        <a-select
          :model-value="filters.status"
          style="width: 160px"
          @update:model-value="handleStatusChange"
        >
          <a-option value="">{{ t('admin.apps.filters.allStatuses') }}</a-option>
          <a-option value="draft">{{ t('admin.apps.filters.draft') }}</a-option>
          <a-option value="published">{{ t('admin.apps.filters.published') }}</a-option>
          <a-option value="offline">{{ t('admin.apps.filters.offline') }}</a-option>
        </a-select>
      </div>
      <span class="text-xs text-gray-400">{{ t('admin.apps.total', { count: total }) }}</span>
    </div>

    <!-- 批量操作工具条 -->
    <div
      v-if="apps.length"
      class="flex flex-wrap items-center gap-3 rounded-xl border border-gray-200 bg-white p-3"
    >
      <a-checkbox :model-value="allSelected" @change="toggleSelectAll">
        {{ t('admin.apps.batch.selectAll') }}
      </a-checkbox>
      <span class="text-xs text-gray-400">
        {{ t('admin.apps.batch.selected', { count: selectedCount }) }}
      </span>
      <div class="ml-auto flex flex-wrap gap-2">
        <a-button
          size="small"
          status="warning"
          :loading="batchLoading"
          :disabled="selectedCount === 0"
          @click="handleBatchOffline"
        >
          {{ t('admin.apps.batch.offline') }}
        </a-button>
        <a-button
          v-if="canDelete"
          size="small"
          status="danger"
          :loading="batchLoading"
          :disabled="selectedCount === 0"
          @click="handleBatchDelete"
        >
          {{ t('admin.apps.batch.delete') }}
        </a-button>
        <a-button
          v-if="selectedCount > 0"
          size="small"
          :disabled="batchLoading"
          @click="clearSelection"
        >
          {{ t('admin.apps.batch.clearSelection') }}
        </a-button>
      </div>
    </div>

    <a-spin :loading="loading" class="block">
      <section v-if="apps.length" class="grid gap-4 xl:grid-cols-2">
        <div
          v-for="app in apps"
          :key="app.id"
          class="flex items-start gap-3"
          :class="{ 'rounded-xl ring-2 ring-blue-400': selectedIds.has(app.id) }"
        >
          <a-checkbox
            :model-value="selectedIds.has(app.id)"
            :disabled="app.is_system"
            :title="app.is_system ? t('admin.apps.systemLockHint') : undefined"
            class="mt-5 shrink-0"
            @change="toggleSelect(app.id)"
          />
          <article class="flex flex-1 flex-col gap-3 rounded-xl border border-gray-200 bg-white p-5">
          <div class="flex items-start justify-between gap-3">
            <div class="flex items-center gap-3">
              <span
                v-if="app.icon && isImageUrl(app.icon)"
                class="inline-flex h-10 w-10 items-center justify-center overflow-hidden rounded-lg bg-gray-50"
              >
                <img :src="app.icon" :alt="app.name" class="h-full w-full object-cover" />
              </span>
              <span
                v-else-if="app.icon"
                class="inline-flex h-10 w-10 items-center justify-center rounded-lg bg-gray-50 text-xl"
                >{{ app.icon }}</span
              >
              <span
                v-else
                class="inline-flex h-10 w-10 items-center justify-center rounded-lg bg-gray-50 text-xl text-gray-400"
                >🤖</span
              >
              <div>
                <h2 class="flex items-center gap-2 text-base font-semibold text-gray-900">
                  {{ app.name }}
                  <a-tag v-if="app.is_system" color="red" size="small">
                    {{ t('admin.apps.systemTag') }}
                  </a-tag>
                </h2>
                <p class="font-mono text-xs text-gray-400">{{ app.id }}</p>
              </div>
            </div>
            <a-tag v-if="app.status" :color="statusColor(app.status)" size="small">
              {{ statusLabel(app.status) }}
            </a-tag>
          </div>

          <p class="text-sm text-gray-600">
            {{ app.description || t('admin.apps.noDescription') }}
          </p>

          <dl class="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
            <div class="flex gap-1">
              <dt class="text-gray-400">{{ t('admin.apps.creator') }}:</dt>
              <dd class="text-gray-700">{{ app.creator_name || '-' }}</dd>
            </div>
            <div class="flex gap-1">
              <dt class="text-gray-400">{{ t('admin.apps.createdAt') }}:</dt>
              <dd class="text-gray-700">{{ formatTimestamp(app.created_at) }}</dd>
            </div>
          </dl>

          <!-- 池治理字段：只读展示 + 数据所有权提示 -->
          <div class="rounded-lg bg-gray-50 p-3">
            <div class="flex flex-wrap items-center gap-2 text-xs">
              <span class="text-gray-400">{{ t('admin.apps.poolFields.primaryPool') }}:</span>
              <a-tag size="small">{{ app.agent_metadata?.primary_pool || '-' }}</a-tag>
              <span class="text-gray-400">{{ t('admin.apps.poolFields.riskLevel') }}:</span>
              <a-tag :color="riskColor(app.agent_metadata?.risk_level)" size="small">{{
                app.agent_metadata?.risk_level || '-'
              }}</a-tag>
              <span class="text-gray-400">{{ t('admin.apps.poolFields.routingPriority') }}:</span>
              <a-tag size="small">{{ app.agent_metadata?.routing_priority ?? '-' }}</a-tag>
              <span class="text-gray-400">{{ t('admin.apps.poolFields.enabled') }}:</span>
              <a-tag
                :color="app.agent_metadata?.enabled ? 'green' : 'gray'"
                size="small"
                >{{
                  app.agent_metadata?.enabled ? t('admin.apps.enabledYes') : t('admin.apps.enabledNo')
                }}</a-tag
              >
            </div>
            <p class="mt-2 text-xs text-gray-400">
              {{ t('admin.apps.poolOwnershipHint') }}
              <router-link
                :to="{ path: '/admin/pool-governance', query: { tab: 'agents' } }"
                class="font-medium text-blue-600 hover:underline"
                >{{ t('admin.apps.goToAgentPool') }}</router-link
              >
            </p>
          </div>

          <div class="mt-auto flex justify-end gap-2">
            <a-button size="small" :data-testid="`app-view-${app.id}`" @click="handleViewDetail(app)">
              {{ t('admin.apps.viewDetail') }}
            </a-button>
            <a-button
              v-if="canUpdate"
              type="primary"
              size="small"
              :disabled="app.is_system"
              :title="app.is_system ? t('admin.apps.systemLockHint') : undefined"
              :data-testid="`app-edit-${app.id}`"
              @click="openEditBasic(app)"
            >
              {{ t('admin.apps.editBasic') }}
            </a-button>
            <a-button
              size="small"
              :data-testid="`app-export-${app.id}`"
              @click="handleExport(app)"
            >
              {{ t('admin.apps.exportButton') }}
            </a-button>
            <a-button
              v-if="canDelete"
              size="small"
              status="danger"
              :disabled="app.is_system"
              :title="app.is_system ? t('admin.apps.systemLockHint') : undefined"
              :data-testid="`app-delete-${app.id}`"
              @click="handleDelete(app)"
            >
              {{ t('admin.apps.deleteButton') }}
            </a-button>
          </div>
          </article>
        </div>
      </section>

      <section
        v-else
        class="rounded-xl border border-dashed border-gray-300 bg-white px-6 py-12 text-center"
      >
        <h2 class="text-lg font-medium text-gray-900">{{ t('admin.apps.emptyTitle') }}</h2>
        <p class="mt-2 text-sm text-gray-500">{{ emptyDescription }}</p>
      </section>
    </a-spin>

    <div v-if="apps.length" class="flex justify-end">
      <AppPagination
        :total="total"
        :current="filters.current_page"
        :page-size="filters.page_size"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
    </div>

    <!-- 编辑基本信息弹窗 -->
    <a-modal
      v-model:visible="modalVisible"
      :title="t('admin.apps.editBasicTitle')"
      :ok-loading="saving"
      :mask-closable="false"
      @ok="submitEditBasic"
    >
      <a-form :model="form" layout="vertical">
        <a-form-item :label="t('admin.apps.appName')" field="name">
          <a-input v-model="form.name" :placeholder="t('admin.apps.namePlaceholder')" />
        </a-form-item>
        <a-form-item :label="t('admin.apps.appDescription')" field="description">
          <a-textarea
            v-model="form.description"
            :placeholder="t('admin.apps.descriptionPlaceholder')"
            :auto-size="{ minRows: 2, maxRows: 6 }"
          />
        </a-form-item>
        <a-form-item :label="t('admin.apps.appIcon')" field="icon">
          <a-input v-model="form.icon" :placeholder="t('admin.apps.iconPlaceholder')" />
        </a-form-item>
      </a-form>
    </a-modal>

    <!-- 导入应用弹窗（OpenAgent / 钰见我 JSON） -->
    <a-modal
      v-model:visible="importVisible"
      :title="t('admin.apps.importTitle')"
      :ok-loading="importLoading"
      :mask-closable="false"
      @ok="submitImport"
    >
      <div class="space-y-3">
        <p class="text-sm text-gray-500">{{ t('admin.apps.importHint') }}</p>
        <input
          type="file"
          accept=".json,application/json"
          class="block w-full text-sm text-slate-500"
          @change="handleImportFileChange"
        />
        <a-checkbox v-model="importOverwrite">{{ t('admin.apps.importOverwrite') }}</a-checkbox>
      </div>
    </a-modal>

    <!-- 创建应用弹窗（name + description + icon） -->
    <a-modal
      v-model:visible="createModalVisible"
      :title="t('admin.apps.createButton')"
      :ok-loading="creating"
      :mask-closable="false"
      @ok="submitCreate"
    >
      <a-form :model="createForm" layout="vertical">
        <a-form-item :label="t('admin.apps.appName')" field="name" required>
          <a-input v-model="createForm.name" :placeholder="t('admin.apps.namePlaceholder')" />
        </a-form-item>
        <a-form-item :label="t('admin.apps.appDescription')" field="description">
          <a-textarea
            v-model="createForm.description"
            :placeholder="t('admin.apps.descriptionPlaceholder')"
            :auto-size="{ minRows: 2, maxRows: 6 }"
          />
        </a-form-item>
        <a-form-item :label="t('admin.apps.appIcon')" field="icon">
          <a-input v-model="createForm.icon" :placeholder="t('admin.apps.iconPlaceholder')" />
        </a-form-item>
      </a-form>
    </a-modal>

    <!-- 删除应用确认弹窗（进入回收站 + 选择留存天数） -->
    <RecycleBinDeleteModal
      :visible="deleteTarget !== null"
      :title="t('admin.apps.deleteTitle')"
      :resource-name="deleteTarget?.name"
      :loading="deleteLoading"
      @update:visible="handleDeleteVisibleChange"
      @confirm="confirmDelete"
    >
      <p class="text-sm text-slate-500">
        {{ deleteTarget ? t('admin.apps.deleteContent', { name: deleteTarget.name }) : '' }}
      </p>
    </RecycleBinDeleteModal>

    <!-- 批量删除应用确认弹窗（进入回收站 + 选择留存天数） -->
    <RecycleBinDeleteModal
      :visible="batchDeleteVisible"
      :title="t('admin.apps.batch.deleteTitle')"
      :loading="batchDeleting"
      @update:visible="(v) => (batchDeleteVisible = v)"
      @confirm="confirmBatchDelete"
    >
      <p class="text-sm text-slate-500">
        {{ t('admin.apps.batch.deleteContent', { count: selectedCount }) }}
      </p>
    </RecycleBinDeleteModal>
  </section>
</template>
