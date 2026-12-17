<script setup lang="ts">
/**
 * 用户文件中心 — 虚拟目录树管理面。
 *
 * 视图：「我的文件」（目录浏览，网格卡片）/「全部文件」（平铺分页）。
 * 删除进入回收站（可恢复）；文件点击经接口返回的 url 打开。
 * 按钮与卡片均走统一抽象层：AppButton + AppCard 基座派生的 FileCard。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { Message } from '@arco-design/web-vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import AppButton from '@/shared/components/AppButton.vue'
import AppConfirmModal from '@/shared/components/AppConfirmModal.vue'
import AppEmpty from '@/shared/components/AppEmpty.vue'
import AppCard from '@/shared/components/AppCard.vue'
import AppModal from '@/shared/components/AppModal.vue'
import FileCard from './components/FileCard.vue'
import {
  addFileCenterEntryToKnowledgeBase,
  createFileCenterFolder,
  deleteFileCenterEntry,
  getFileCenterKnowledgeOptions,
  listAllFileCenterFiles,
  listFileCenterEntries,
  updateFileCenterEntry,
  uploadFileCenterFile,
} from '@/shared/services/file-center'
import type {
  FileCenterAllFile,
  FileCenterEntry,
  FileCenterKnowledgeOption,
} from '@/shared/models/file-center'
import { getErrorMessage } from '@/shared/utils/error'
import { formatBytes } from '@/shared/utils/format-bytes'
import {
  formatFileCenterTimestamp,
} from './utils/file-time'
import { notifyRecycleDeleteReceipt } from '@/shared/utils/recycle-delete-feedback'
import { isDesktopClient } from '@/shared/config'
import { openWorkbench } from '@/shared/views/workbench'
import StorageUsageCard from '@/user/components/StorageUsageCard.vue'
import { useStorageUsage } from '@/user/hooks/use-storage-usage'
import AppPagination from '@/shared/components/AppPagination.vue'
import { usePagination } from '@/shared/hooks/use-pagination'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()

type ViewKey = 'browse' | 'all' | 'local'
const activeView = ref<ViewKey>('browse')

type LocalFileEntry = {
  name: string
  path: string
  size: number
  mtime: number
  is_dir: boolean
}

type DesktopLocalFileApi = {
  listLocalFiles?: (payload?: { directory?: string; root?: string }) => Promise<{
    ok: boolean
    directory?: string
    entries?: LocalFileEntry[]
    error?: string
  }>
  pickFiles?: () => Promise<{ ok: boolean; cancelled?: boolean; paths?: string[] }>
  copyLocalFile?: (payload: {
    sourcePath: string
    targetDir?: string
    root?: string
  }) => Promise<{ ok: boolean; path?: string; name?: string; size?: number; error?: string }>
  openLocalPath?: (payload: { path: string }) => Promise<{ ok: boolean; error?: string }>
  revealLocalPath?: (payload: { path: string }) => Promise<{ ok: boolean; error?: string }>
  deleteLocalPath?: (payload: { path: string }) => Promise<{
    ok: boolean
    removed?: boolean
    error?: string
  }>
}

const desktopLocalApi = (
  window as unknown as { yujianwoDesktop?: DesktopLocalFileApi }
).yujianwoDesktop
const isDesktopEnv = computed(
  () => isDesktopClient() && typeof desktopLocalApi?.listLocalFiles === 'function',
)
const localLoading = ref(false)
const localUploading = ref(false)
const localError = ref('')
const localDirectory = ref('')
const localEntries = ref<LocalFileEntry[]>([])
const localFileCenter = computed(() => ({
  bytes: localEntries.value
    .filter((entry) => !entry.is_dir)
    .reduce((sum, entry) => sum + Number(entry.size || 0), 0),
  count: localEntries.value.filter((entry) => !entry.is_dir).length,
  available: isDesktopEnv.value,
}))

/* ---------------- 我的文件（目录浏览） ---------------- */

const loading = ref(false)
const entries = ref<FileCenterEntry[]>([])
const pathStack = ref<Array<{ id: string; name: string }>>([])
const currentParentId = computed(() =>
  pathStack.value.length ? pathStack.value[pathStack.value.length - 1].id : null,
)

const loadEntries = async () => {
  loading.value = true
  try {
    const result = await listFileCenterEntries(currentParentId.value)
    entries.value = result.items || []
  } catch (error) {
    Message.error(getErrorMessage(error, t('fileCenter.loadFailed')))
  } finally {
    loading.value = false
  }
}

const enterFolder = (entry: FileCenterEntry) => {
  pathStack.value.push({ id: entry.id, name: entry.name })
  void loadEntries()
}

const jumpTo = (index: number) => {
  pathStack.value = pathStack.value.slice(0, index)
  void loadEntries()
}

const refresh = () => {
  void loadEntries()
}

const extensionOf = (name: string): string => {
  const match = /\.([a-z0-9]+)\s*$/i.exec(String(name || ''))
  return match ? match[1].toLowerCase() : ''
}

/**
 * 文件打开：统一走右侧工作台「文件」作业面（预览 + 文本编辑 + 让小钰改）。
 * 不再用 window.open 新标签，也不再页内弹窗——工作台已上提全局布局（0.2b）。
 */
const openFile = (entry: {
  name: string
  url: string | null
  id?: string
  entry_id?: string
  upload_file_id?: string | null
}) => {
  const url = String(entry.url || '').trim()
  if (!url) {
    Message.info(t('fileCenter.noPreview'))
    return
  }
  openWorkbench({
    type: 'file',
    url,
    name: entry.name,
    extension: extensionOf(entry.name),
    entry_id: String(entry.entry_id || entry.id || ''),
    upload_file_id: String(entry.upload_file_id || ''),
  })
}

const openAllFile = (item: FileCenterAllFile) => {
  if (item.read_only && item.knowledge_base_id) {
    void router.push({
      name: 'space-datasets-detail',
      params: { dataset_id: item.knowledge_base_id },
    })
    return
  }
  openFile(item)
}

/* ---------------- 容量展示（与知识库同一套 StorageQuotaService） ---------------- */

const {
  usage: storageUsage,
  loading: storageUsageLoading,
  failed: storageUsageFailed,
  refresh: refreshStorageUsage,
} = useStorageUsage()

const openEntry = (entry: FileCenterEntry) => {
  if (entry.is_folder) {
    enterFolder(entry)
  } else {
    openFile(entry)
  }
}

/* ---------------- 上传（当前目录） ---------------- */

const uploadInputRef = ref<HTMLInputElement | null>(null)
const uploading = ref(false)

const triggerUpload = () => {
  uploadInputRef.value?.click()
}

const onUploadPicked = async (event: Event) => {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  // 复位以允许连续选择同一个文件
  input.value = ''
  if (!file) return
  uploading.value = true
  try {
    await uploadFileCenterFile(file, currentParentId.value)
    Message.success(t('fileCenter.uploadSuccess'))
    // 上传成功同时刷新目录列表与容量用量：只刷列表会让「已用/文件数」停留在旧值，
    // 用户必须手动刷新页面才看到变化（2026-11-13 实测）。
    await Promise.all([loadEntries(), refreshStorageUsage()])
  } catch (error) {
    Message.error(getErrorMessage(error, t('fileCenter.uploadFailed')))
  } finally {
    uploading.value = false
  }
}

/* ---------------- 搜索（前端过滤当前视图） ---------------- */

const searchWord = ref('')

const filteredEntries = computed(() => {
  const keyword = searchWord.value.trim().toLowerCase()
  if (!keyword) return entries.value
  return entries.value.filter((entry) => entry.name.toLowerCase().includes(keyword))
})

// 「全部文件」的搜索走服务端（账号级），不再只过滤当前分页；「我的文件」仍是本地过滤当前目录。
const allSearchWord = ref('')
const filteredAllFiles = computed(() => allFiles.value)
let allSearchTimer: ReturnType<typeof setTimeout> | null = null
const handleAllSearchChange = () => {
  if (allSearchTimer) clearTimeout(allSearchTimer)
  allSearchTimer = setTimeout(() => {
    allPage.value = 1
    void loadAllFiles()
  }, 300)
}
// 用 watch 而不是依赖 a-input-search 的 @change（实测该事件未按预期触发，搜索请求不带 keyword）
watch(allSearchWord, () => handleAllSearchChange())
const handleAllSourceChange = () => {
  allPage.value = 1
  void loadAllFiles()
}

/* ---------------- 全部文件（平铺分页） ---------------- */

const allLoading = ref(false)
const allFiles = ref<FileCenterAllFile[]>([])
const allPage = ref(1)
const allPageSize = ref(24)
const allTotal = ref(0)
const allSourceFilter = ref('all')

const loadAllFiles = async () => {
  allLoading.value = true
  try {
    const result = await listAllFileCenterFiles(
      allPage.value,
      allPageSize.value,
      allSearchWord.value.trim(),
      allSourceFilter.value === 'all' ? '' : allSourceFilter.value,
    )
    allFiles.value = result.items || []
    allTotal.value = result.total || 0
  } catch (error) {
    Message.error(getErrorMessage(error, t('fileCenter.loadFailed')))
  } finally {
    allLoading.value = false
  }
}
const { onPageChange: onAllPageChange, onPageSizeChange: onAllPageSizeChange } = usePagination({
  page: allPage,
  pageSize: allPageSize,
  total: allTotal,
  reload: loadAllFiles,
})

watch(activeView, (view) => {
  if (view === 'all') {
    void loadAllFiles()
  }
})

/* ---------------- 加入知识库 ---------------- */

const knowledgeModalVisible = ref(false)
const knowledgeSubmitting = ref(false)
const knowledgeTarget = ref<{ entry_id: string; name: string } | null>(null)
const knowledgeOptions = ref<FileCenterKnowledgeOption[]>([])
const selectedKnowledgeBase = ref('')
const duplicateConfirmed = ref(false)
const selectedKnowledgeOption = computed(
  () =>
    knowledgeOptions.value.find((item) => item.id === selectedKnowledgeBase.value) ||
    null,
)
const crossLibraryBlocking = computed(() => {
  const chosen = selectedKnowledgeOption.value
  if (!chosen || chosen.has_file) return null
  return knowledgeOptions.value.find((item) => item.has_file) || null
})
const knowledgeConfirmText = computed(() =>
  duplicateConfirmed.value
    ? t('fileCenter.confirmAddOther')
    : t('fileCenter.confirm'),
)

watch(selectedKnowledgeBase, () => {
  duplicateConfirmed.value = false
})

const openAddToKnowledge = async (target: {
  entry_id?: string | null
  id?: string
  name: string
}) => {
  const entryId = String(target.entry_id || target.id || '')
  if (!entryId) return
  try {
    const result = await getFileCenterKnowledgeOptions(entryId)
    knowledgeTarget.value = { entry_id: result.entry_id, name: result.name }
    knowledgeOptions.value = result.knowledge_bases || []
    selectedKnowledgeBase.value = ''
    duplicateConfirmed.value = false
    knowledgeModalVisible.value = true
  } catch (error) {
    Message.error(getErrorMessage(error, t('fileCenter.operateFailed')))
  }
}

const submitAddToKnowledge = async () => {
  if (!knowledgeTarget.value) return
  const chosen = selectedKnowledgeOption.value
  if (!chosen) {
    Message.warning(t('fileCenter.selectKnowledgeBaseRequired'))
    return
  }
  if (chosen.has_file) {
    Message.info(t('fileCenter.alreadyExistsInKnowledge', { name: chosen.name }))
    return
  }
  const other = crossLibraryBlocking.value
  if (other && !duplicateConfirmed.value) {
    duplicateConfirmed.value = true
    return
  }
  knowledgeSubmitting.value = true
  try {
    const result = await addFileCenterEntryToKnowledgeBase(
      knowledgeTarget.value.entry_id,
      {
        knowledge_base_id: chosen.id,
        confirm_duplicate: duplicateConfirmed.value,
      },
    )
    if (result.already_exists) {
      Message.info(
        t('fileCenter.alreadyExistsInKnowledge', { name: result.knowledge_base_name }),
      )
    } else {
      Message.success(
        t('fileCenter.addedToKnowledge', { name: result.knowledge_base_name }),
      )
    }
    knowledgeModalVisible.value = false
    if (activeView.value === 'all') void loadAllFiles()
    else void loadEntries()
    void refreshStorageUsage()
  } catch (error) {
    Message.error(getErrorMessage(error, t('fileCenter.operateFailed')))
  } finally {
    knowledgeSubmitting.value = false
  }
}

/* ---------------- 新建 / 重命名 ---------------- */

type NameModalState = {
  visible: boolean
  title: string
  action: 'mkdir' | 'rename'
  entry: FileCenterEntry | null
}
const showNameModal = ref<NameModalState>({
  visible: false,
  title: '',
  action: 'mkdir',
  entry: null,
})
const nameModalValue = ref('')
const nameSubmitting = ref(false)

const onCreateFolder = () => {
  nameModalValue.value = ''
  showNameModal.value = {
    visible: true,
    title: t('fileCenter.newFolderTitle'),
    action: 'mkdir',
    entry: null,
  }
}

const onRename = (entry: FileCenterEntry) => {
  nameModalValue.value = entry.name
  showNameModal.value = { visible: true, title: t('fileCenter.renameTitle'), action: 'rename', entry }
}

const submitNameModal = async () => {
  const value = nameModalValue.value.trim()
  if (!value) {
    Message.warning(t('fileCenter.nameRequired'))
    return
  }
  nameSubmitting.value = true
  try {
    if (showNameModal.value.action === 'mkdir') {
      await createFileCenterFolder(currentParentId.value, value)
    } else if (showNameModal.value.entry) {
      await updateFileCenterEntry(showNameModal.value.entry.id, { name: value })
    }
    showNameModal.value.visible = false
    refresh()
  } catch (error) {
    Message.error(getErrorMessage(error, t('fileCenter.operateFailed')))
  } finally {
    nameSubmitting.value = false
  }
}

/* ---------------- 移动 ---------------- */

const moveModalVisible = ref(false)
const moveSubmitting = ref(false)
const moveTarget = ref<FileCenterEntry | null>(null)
/** 空串表示账号根目录 */
const moveToFolder = ref<string>('')
const folderOptions = ref<Array<{ value: string; label: string; depth: number }>>([])

// 移动：加载全部目录树（BFS），弹窗选择目标目录
const loadFolderOptions = async () => {
  const options: Array<{ value: string; label: string; depth: number }> = []
  const queue: Array<{ id: string | null; label: string; depth: number }> = [
    { id: null, label: t('fileCenter.root'), depth: 0 },
  ]
  while (queue.length) {
    const node = queue.shift()!
    if (node.id) options.push({ value: node.id, label: node.label, depth: node.depth })
    if (node.depth >= 6) continue
    const result = await listFileCenterEntries(node.id)
    for (const item of result.items || []) {
      if (item.is_folder) {
        queue.push({
          id: item.id,
          label: `${'　'.repeat(node.depth + 1)}${item.name}`,
          depth: node.depth + 1,
        })
      }
    }
  }
  folderOptions.value = options
}

const onMove = async (entry: FileCenterEntry) => {
  moveTarget.value = entry
  moveToFolder.value = ''
  try {
    await loadFolderOptions()
    moveModalVisible.value = true
  } catch (error) {
    Message.error(getErrorMessage(error, t('fileCenter.loadFailed')))
  }
}

const submitMove = async () => {
  if (!moveTarget.value) return
  if (moveTarget.value.is_folder && moveToFolder.value === moveTarget.value.id) {
    Message.warning(t('fileCenter.moveIntoItself'))
    return
  }
  moveSubmitting.value = true
  try {
    await updateFileCenterEntry(moveTarget.value.id, {
      parent_id: moveToFolder.value || null,
    })
    moveModalVisible.value = false
    refresh()
  } catch (error) {
    Message.error(getErrorMessage(error, t('fileCenter.operateFailed')))
  } finally {
    moveSubmitting.value = false
  }
}

/* ---------------- 删除（回收站，可恢复） ---------------- */

const deleteVisible = ref(false)
const deleteSubmitting = ref(false)
const deleteTarget = ref<FileCenterEntry | null>(null)
const deleteHasKnowledgeRefs = computed(
  () => (deleteTarget.value?.knowledge_references?.length || 0) > 0,
)

const onDelete = (entry: FileCenterEntry) => {
  deleteTarget.value = entry
  deleteVisible.value = true
}

const submitDelete = async () => {
  if (!deleteTarget.value) return
  deleteSubmitting.value = true
  try {
    const receipt = await deleteFileCenterEntry(deleteTarget.value.id)
    Message.success(
      deleteHasKnowledgeRefs.value
        ? t('fileCenter.keptKnowledgeDeleteSuccess')
        : t('fileCenter.deleteSuccess'),
    )
    notifyRecycleDeleteReceipt(t, receipt)
    deleteVisible.value = false
    refresh()
  } catch (error) {
    Message.error(getErrorMessage(error, t('fileCenter.operateFailed')))
  } finally {
    deleteSubmitting.value = false
  }
}

const localOperationError = (error?: string) => {
  if (error === 'file_moved_or_deleted') return t('fileCenter.local.missing')
  if (error === 'source_missing') return t('fileCenter.local.sourceMissing')
  if (error === 'path_outside_local_kb_root') return t('fileCenter.local.outsideRoot')
  return t('fileCenter.operateFailed')
}

const loadLocalFiles = async () => {
  if (!isDesktopEnv.value || !desktopLocalApi?.listLocalFiles) return
  localLoading.value = true
  localError.value = ''
  try {
    const result = await desktopLocalApi.listLocalFiles({})
    if (!result?.ok) {
      localError.value = localOperationError(result?.error)
      return
    }
    localDirectory.value = result.directory || ''
    localEntries.value = result.entries || []
  } catch (error) {
    localError.value = getErrorMessage(error, t('fileCenter.operateFailed'))
  } finally {
    localLoading.value = false
  }
}

const uploadLocalFiles = async () => {
  if (!desktopLocalApi?.pickFiles || !desktopLocalApi?.copyLocalFile) return
  const picked = await desktopLocalApi.pickFiles()
  if (!picked?.ok || !picked.paths?.length) return
  localUploading.value = true
  try {
    for (const sourcePath of picked.paths) {
      const result = await desktopLocalApi.copyLocalFile({
        sourcePath,
        targetDir: localDirectory.value,
      })
      if (!result?.ok) {
        Message.error(localOperationError(result?.error))
        break
      }
    }
    Message.success(t('fileCenter.uploadSuccess'))
    await loadLocalFiles()
  } catch (error) {
    Message.error(getErrorMessage(error, t('fileCenter.operateFailed')))
  } finally {
    localUploading.value = false
  }
}

const openLocalEntry = async (entry: LocalFileEntry) => {
  if (!desktopLocalApi?.openLocalPath) return
  const result = await desktopLocalApi.openLocalPath({ path: entry.path })
  if (!result?.ok) Message.error(localOperationError(result?.error))
}

const revealLocalEntry = async (entry: LocalFileEntry) => {
  if (!desktopLocalApi?.revealLocalPath) return
  const result = await desktopLocalApi.revealLocalPath({ path: entry.path })
  if (!result?.ok) Message.error(localOperationError(result?.error))
}

const revealLocalDirectory = async () => {
  if (!desktopLocalApi?.revealLocalPath || !localDirectory.value) return
  const result = await desktopLocalApi.revealLocalPath({ path: localDirectory.value })
  if (!result?.ok) Message.error(localOperationError(result?.error))
}

const deleteLocalEntry = async (entry: LocalFileEntry) => {
  if (!desktopLocalApi?.deleteLocalPath) return
  const result = await desktopLocalApi.deleteLocalPath({ path: entry.path })
  if (!result?.ok) {
    Message.error(localOperationError(result?.error))
    return
  }
  Message.success(t('fileCenter.deleteSuccess'))
  await loadLocalFiles()
}

watch(activeView, (value) => {
  if (value === 'local') void loadLocalFiles()
})

onMounted(() => {
  if (route?.query?.view === 'all') {
    activeView.value = 'all'
    if (typeof route.query.keyword === 'string') {
      allSearchWord.value = route.query.keyword
    }
  } else {
    void loadEntries()
  }
  void refreshStorageUsage()
  if (isDesktopEnv.value) void loadLocalFiles()
})
</script>

<template>
  <AppPageScroll class="file-center-page" padding="none">
    <StorageUsageCard
      class="mb-4"
      :usage="storageUsage"
      :local-file-center="isDesktopEnv ? localFileCenter : null"
      :loading="storageUsageLoading"
      :failed="storageUsageFailed"
      :show-local="isDesktopEnv"
      show-upgrade
      data-test="file-usage"
      @refresh="refreshStorageUsage"
      @upgrade="router.push({ name: 'membership-index' })"
    />
    <a-tabs v-model:active-key="activeView" class="file-center-tabs">
      <!-- 我的文件：目录浏览 -->
      <a-tab-pane key="browse" :title="t('fileCenter.tabs.browse')">
        <div class="file-toolbar">
          <nav class="file-breadcrumb">
            <button
              type="button"
              class="crumb"
              :class="{ 'is-leaf': pathStack.length === 0 }"
              @click="jumpTo(0)"
            >
              <icon-home />
              <span>{{ t('fileCenter.root') }}</span>
            </button>
            <template v-for="(node, index) in pathStack" :key="node.id">
              <span class="crumb-sep">/</span>
              <button
                type="button"
                class="crumb"
                :class="{ 'is-leaf': index === pathStack.length - 1 }"
                @click="jumpTo(index + 1)"
              >
                {{ node.name }}
              </button>
            </template>
          </nav>
          <div class="file-toolbar__actions">
            <input
              ref="uploadInputRef"
              type="file"
              class="file-upload-input"
              @change="onUploadPicked"
            />
            <a-input-search
              v-model="searchWord"
              :placeholder="t('fileCenter.searchPlaceholder')"
              size="small"
              class="file-search"
              allow-clear
            />
            <AppButton variant="primary" size="small" :loading="uploading" @click="triggerUpload">
              <template #icon><icon-upload /></template>
              {{ t('fileCenter.upload') }}
            </AppButton>
            <AppButton variant="outline" size="small" @click="onCreateFolder">
              <template #icon><icon-folder-add /></template>
              {{ t('fileCenter.newFolder') }}
            </AppButton>
            <AppButton
              variant="outline"
              size="small"
              icon-only
              :title="t('fileCenter.refresh')"
              @click="refresh"
            >
              <template #icon><icon-refresh /></template>
            </AppButton>
          </div>
        </div>

        <a-spin :loading="loading" class="file-spin">
          <div v-if="filteredEntries.length" class="file-grid">
            <FileCard
              v-for="entry in filteredEntries"
              :key="entry.id"
              :name="entry.name"
              :is-folder="entry.is_folder"
              :source="entry.source"
              :url="entry.url"
              :size="entry.size"
              :created-at="entry.created_at"
              :in-my-assets="!!entry.in_my_assets"
              :knowledge-count="(entry.knowledge_references || []).length"
              :show-add-to-knowledge="!entry.is_folder"
              @click="openEntry(entry)"
              @rename="onRename(entry)"
              @move="onMove(entry)"
              @delete="onDelete(entry)"
              @add-to-knowledge="openAddToKnowledge(entry)"
            />
          </div>

          <AppEmpty
            v-else-if="!loading"
            variant="page"
            :title="searchWord ? t('fileCenter.searchEmpty') : t('fileCenter.empty')"
            :hint="searchWord ? '' : t('fileCenter.emptyBrowseHint')"
          >
            <template #icon><icon-folder /></template>
            <template #actions>
              <AppButton v-if="!searchWord" variant="primary" @click="onCreateFolder">
                <template #icon><icon-folder-add /></template>
                {{ t('fileCenter.newFolder') }}
              </AppButton>
            </template>
          </AppEmpty>
        </a-spin>
      </a-tab-pane>

      <!-- 全部文件：平铺分页 -->
      <a-tab-pane key="all" :title="t('fileCenter.tabs.all')">
        <div class="file-toolbar">
          <a-input-search
            v-model="allSearchWord"
            :placeholder="t('fileCenter.searchAllPlaceholder')"
            size="small"
            class="file-search"
            allow-clear
            @change="handleAllSearchChange"
            @search="handleAllSearchChange"
          />
          <a-select
            v-model="allSourceFilter"
            size="small"
            class="file-source-filter"
            data-test="source-filter"
            @change="handleAllSourceChange"
          >
            <a-option value="all">{{ t('fileCenter.sourceFilters.all') }}</a-option>
            <a-option value="upload">{{ t('fileCenter.sourceFilters.upload') }}</a-option>
            <a-option value="knowledge">{{ t('fileCenter.sourceFilters.knowledge') }}</a-option>
            <a-option value="artifact">{{ t('fileCenter.sourceFilters.artifact') }}</a-option>
            <a-option value="render">{{ t('fileCenter.sourceFilters.render') }}</a-option>
          </a-select>
          <div class="file-toolbar__actions">
            <AppButton
              variant="outline"
              size="small"
              icon-only
              :title="t('fileCenter.refresh')"
              @click="loadAllFiles"
            >
              <template #icon><icon-refresh /></template>
            </AppButton>
          </div>
        </div>
        <a-spin :loading="allLoading" class="file-spin">
          <div v-if="filteredAllFiles.length" class="file-grid">
            <FileCard
              v-for="item in filteredAllFiles"
              :key="item.entry_id || `${item.upload_file_id}-${item.document_id}`"
              :name="item.name"
              :source="item.source"
              :url="item.url"
              :size="item.size"
              :created-at="item.created_at"
              :read-only="!!item.read_only"
              :in-my-assets="!!item.in_my_assets"
              :knowledge-count="(item.knowledge_references || []).length"
              :show-ops="false"
              :show-add-to-knowledge="!!item.entry_id && !item.read_only"
              @click="openAllFile(item)"
              @add-to-knowledge="openAddToKnowledge(item)"
            />
          </div>

          <AppEmpty
            v-else-if="!allLoading"
            variant="page"
            :title="searchWord ? t('fileCenter.searchEmpty') : t('fileCenter.empty')"
            :hint="searchWord ? '' : t('fileCenter.emptyAllHint')"
          >
            <template #icon><icon-folder /></template>
          </AppEmpty>
        </a-spin>

        <div v-if="allTotal > allPageSize" class="file-pagination">
          <AppPagination
            :current="allPage"
            :page-size="allPageSize"
            :total="allTotal"
            @change="onAllPageChange"
            @page-size-change="onAllPageSizeChange"
          />
        </div>
      </a-tab-pane>

      <!-- 本机文件：仅桌面客户端可见；文件在用户电脑上，不经服务端中转 -->
      <a-tab-pane v-if="isDesktopEnv" key="local" :title="t('fileCenter.tabs.local')">
        <div class="file-toolbar">
          <div class="min-w-0 truncate text-xs text-muted">
            {{ localDirectory || t('fileCenter.local.emptyHint') }}
          </div>
          <div class="file-toolbar__actions">
            <AppButton
              variant="primary"
              size="small"
              :loading="localUploading"
              @click="uploadLocalFiles"
            >
              {{ t('fileCenter.local.upload') }}
            </AppButton>
            <AppButton variant="outline" size="small" @click="revealLocalDirectory">
              {{ t('fileCenter.local.openDirectory') }}
            </AppButton>
            <AppButton
              variant="outline"
              size="small"
              icon-only
              :title="t('fileCenter.refresh')"
              @click="loadLocalFiles"
            >
              <template #icon><icon-refresh /></template>
            </AppButton>
          </div>
        </div>

        <p v-if="localError" class="text-xs text-muted">{{ localError }}</p>

        <a-spin :loading="localLoading" class="file-spin">
          <div v-if="localEntries.length" class="file-grid">
            <AppCard
              v-for="entry in localEntries"
              :key="entry.path"
              variant="surface"
              padding="small"
              interactive
              @click="openLocalEntry(entry)"
            >
              <template #title>
                <span class="block truncate text-sm font-medium text-text">{{ entry.name }}</span>
              </template>
              <template #meta>
                <span class="text-xs text-muted">
                  {{ entry.is_dir ? t('fileCenter.typeFolder') : formatBytes(entry.size) }}
                  · {{ formatFileCenterTimestamp(entry.mtime) }}
                </span>
              </template>
              <template #actions>
                <div class="flex items-center gap-1">
                  <AppButton variant="text" size="mini" @click="openLocalEntry(entry)">
                    {{ t('fileCenter.local.open') }}
                  </AppButton>
                  <AppButton variant="text" size="mini" @click="revealLocalEntry(entry)">
                    {{ t('fileCenter.local.reveal') }}
                  </AppButton>
                  <AppButton
                    variant="text"
                    size="mini"
                    status="danger"
                    @click="deleteLocalEntry(entry)"
                  >
                    {{ t('fileCenter.delete') }}
                  </AppButton>
                </div>
              </template>
            </AppCard>
          </div>

          <AppEmpty
            v-else-if="!localLoading"
            variant="page"
            :title="t('fileCenter.local.empty')"
            :hint="t('fileCenter.local.emptyHint')"
          >
            <template #icon><icon-folder /></template>
          </AppEmpty>
        </a-spin>
      </a-tab-pane>
    </a-tabs>

    <!-- 新建 / 重命名 -->
    <AppModal
      v-model:visible="showNameModal.visible"
      :title="showNameModal.title"
      :confirm-text="t('fileCenter.confirm')"
      :loading="nameSubmitting"
      @confirm="submitNameModal"
    >
      <a-input
        v-model="nameModalValue"
        :placeholder="t('fileCenter.namePlaceholder')"
        allow-clear
        @press-enter="submitNameModal"
      />
    </AppModal>

    <!-- 移动到 -->
    <AppModal
      v-model:visible="moveModalVisible"
      :title="t('fileCenter.moveTitle')"
      :confirm-text="t('fileCenter.confirm')"
      :loading="moveSubmitting"
      @confirm="submitMove"
    >
      <a-select v-model="moveToFolder" :placeholder="t('fileCenter.movePlaceholder')">
        <a-option value="">{{ t('fileCenter.root') }}</a-option>
        <a-option v-for="option in folderOptions" :key="option.value" :value="option.value">
          {{ option.label }}
        </a-option>
      </a-select>
    </AppModal>

    <!-- 加入知识库 -->
    <AppModal
      v-model:visible="knowledgeModalVisible"
      :title="t('fileCenter.addToKnowledgeTitle')"
      :confirm-text="knowledgeConfirmText"
      :loading="knowledgeSubmitting"
      @confirm="submitAddToKnowledge"
    >
      <div class="knowledge-form">
        <p class="text-xs text-muted">{{ t('fileCenter.addToKnowledgeHint') }}</p>
        <p v-if="knowledgeTarget" class="text-sm font-medium">
          {{ knowledgeTarget.name }}
        </p>
        <p v-if="!knowledgeOptions.length" class="text-sm text-muted">
          {{ t('fileCenter.noKnowledgeBases') }}
        </p>
        <a-select
          v-else
          v-model="selectedKnowledgeBase"
          :placeholder="t('fileCenter.selectKnowledgeBase')"
          data-test="knowledge-base-select"
        >
          <a-option
            v-for="option in knowledgeOptions"
            :key="option.id"
            :value="option.id"
            :disabled="option.has_file"
          >
            {{
              option.has_file
                ? t('fileCenter.alreadyInKnowledgeBase', { name: option.name })
                : option.name
            }}
          </a-option>
        </a-select>
        <p v-if="crossLibraryBlocking" class="text-xs text-warning" data-test="cross-library-warning">
          {{
            t('fileCenter.crossLibraryWarning', {
              name: crossLibraryBlocking.name,
              target: selectedKnowledgeOption?.name || '',
            })
          }}
        </p>
      </div>
    </AppModal>

    <!-- 删除确认（移入回收站，可恢复） -->
    <AppConfirmModal
      v-model:visible="deleteVisible"
      :title="t('fileCenter.deleteTitle')"
      :message="
        deleteHasKnowledgeRefs
          ? t('fileCenter.keptKnowledgeDeleteConfirm')
          : t('fileCenter.deleteConfirm')
      "
      :target="deleteTarget?.name || ''"
      :confirm-text="
        deleteHasKnowledgeRefs
          ? t('fileCenter.keptKnowledgeDeleteAction')
          : t('fileCenter.deleteAction')
      "
      :loading="deleteSubmitting"
      @confirm="submitDelete"
    />
  </AppPageScroll>
</template>

<style scoped>
.file-center-page {
  padding: 16px;
}

.file-spin {
  display: block;
  min-height: 240px;
}

/* ---------------- 工具栏 ---------------- */

.file-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}

.file-toolbar__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  min-width: 0;
}

/* 隐藏的原生文件选择器（由「上传文件」按钮触发） */
.file-upload-input {
  display: none;
}

/* 搜索框（工具栏内定宽，窄屏自适应） */
.file-search {
  width: 200px;
  max-width: 100%;
  min-width: 0;
  flex: 0 1 200px;
}

.file-source-filter {
  width: 140px;
}

.knowledge-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.file-breadcrumb {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-wrap: wrap;
  min-width: 0;
}

.crumb {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 220px;
  padding: 4px 8px;
  border: none;
  background: none;
  cursor: pointer;
  font-size: 13px;
  color: var(--aicss-muted);
  border-radius: var(--aicss-radius-sm);
  transition: color 0.16s, background 0.16s;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.crumb:hover {
  color: var(--aicss-accent);
  background: var(--aicss-accent-soft);
}

.crumb.is-leaf {
  color: var(--aicss-text);
  font-weight: 500;
}

.crumb-sep {
  color: var(--aicss-subtle);
  font-size: 12px;
}

/* ---------------- 网格（卡片视觉见 AppCard / FileCard） ---------------- */

.file-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 12px;
}

/* ---------------- 分页 ---------------- */

.file-pagination {
  display: flex;
  justify-content: center;
  margin-top: 16px;
}
</style>
