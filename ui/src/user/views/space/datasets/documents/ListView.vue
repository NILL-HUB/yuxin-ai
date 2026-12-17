<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import MaterialDetailDrawer from '../detail/components/MaterialDetailDrawer.vue'
import { useRoute, useRouter } from 'vue-router'
import {
  useChunkedUploadKnowledgeDocument,
  useGetKnowledgeBase,
  useGetKnowledgeDocumentsWithPage,
  useUploadKnowledgeDocument,
} from '@/user/hooks/use-knowledge-base'
import { SINGLE_UPLOAD_THRESHOLD } from '@/shared/services/chunked-upload'
import { deleteKnowledgeDocument, getPartitions, reparseKnowledgeDocument } from '@/shared/services/knowledge-base'
import RecycleBinDeleteModal from '@/user/components/recycle-bin/UserRecycleBinDeleteModal.vue'
import HitTestingModal from '@/user/views/space/datasets/documents/components/HitTestingModal.vue'
import { formatTimestampLong } from '@/shared/utils/time-formatter'
import { Message } from '@arco-design/web-vue'
import { getErrorMessage } from '@/shared/utils/error'
import {
  notifyRecycleDeleteReceipt,
  type RecycleDeleteReceipt,
} from '@/shared/utils/recycle-delete-feedback'
import { isDesktopClient } from '@/shared/config'
import { importLocalKnowledgeDocuments } from '@/shared/services/knowledge-base'
import AppPageScroll from '@/shared/components/AppPageScroll.vue'
import AppTableScroll from '@/shared/components/AppTableScroll.vue'

type DocumentRecord = Record<string, unknown>

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const hitModalVisible = ref(false)
const searchInput = ref('')
const { knowledgeBase: dataset, loadKnowledgeBase: loadDataset } = useGetKnowledgeBase()
const { loading, documents, paginator, loadDocuments } = useGetKnowledgeDocumentsWithPage()
const { loading: uploadLoading, handleUploadDocument } = useUploadKnowledgeDocument()
const {
  loading: chunkedUploadLoading,
  progress: chunkedUploadProgress,
  uploadDocument: chunkedUploadDocument,
} = useChunkedUploadKnowledgeDocument()
const fileInputRef = ref<HTMLInputElement | null>(null)
const partitions = ref<Array<{ id: string; name: string; parent_id?: string }>>([])
const uploadPartitionId = ref('')
let documentPollTimer: number | null = null

const loadPartitions = async () => {
  if (!datasetId.value) return
  try {
    const resp = await getPartitions(datasetId.value)
    partitions.value = (resp.data || []) as Array<{ id: string; name: string; parent_id?: string }>
  } catch {
    partitions.value = []
  }
}

const stopDocumentPolling = () => {
  if (documentPollTimer !== null) {
    window.clearInterval(documentPollTimer)
    documentPollTimer = null
  }
}
const hasProcessingDocuments = computed(() =>
  documents.value.some((doc) =>
    ['waiting', 'pending', 'parsing', 'splitting', 'indexing'].includes(
      String((doc as Record<string, unknown>).status || '').toLowerCase(),
    ),
  ),
)
watch(hasProcessingDocuments, (processing) => {
  if (processing && documentPollTimer === null && datasetId.value) {
    documentPollTimer = window.setInterval(() => {
      void loadDocuments(datasetId.value, req.value)
    }, 3000)
  } else if (!processing) {
    stopDocumentPolling()
  }
})
onUnmounted(stopDocumentPolling)

const resolvedUploadLoading = computed(
  () => uploadLoading.value || chunkedUploadLoading.value,
)
const uploadProgressText = computed(() =>
  t('space.datasets.documents.uploadProgress', {
    percent: chunkedUploadProgress.value.percent,
  }),
)

// 删除确认卡片：进入回收站 + 选择留存天数
const deleteTarget = ref<{ id: string; name: string } | null>(null)
const deleteLoading = ref(false)
const handleDelete = (record: DocumentRecord) => {
  deleteTarget.value = { id: String(record.id || ''), name: String(record.name || record.title || '') }
}
const confirmDelete = async (retentionDays: number) => {
  if (!deleteTarget.value) return
  deleteLoading.value = true
  try {
    const resp = await deleteKnowledgeDocument(datasetId.value, deleteTarget.value.id, retentionDays)
    Message.success(t('space.datasets.documents.deleteSuccess'))
    notifyRecycleDeleteReceipt(t, resp.data as RecycleDeleteReceipt)
    deleteTarget.value = null
    await loadDocuments(datasetId.value, req.value)
    await loadDataset(datasetId.value)
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.documents.deleteFailed')))
  } finally {
    deleteLoading.value = false
  }
}

// 触发隐藏的文件选择器
const triggerFileInput = () => {
  fileInputRef.value?.click()
}

// 文件选择后按大小分流上传，成功后刷新文档列表与知识库详情
const handleFileChange = async (event: Event) => {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0]
  // 重置 input 的 value，便于重复选择同一文件
  target.value = ''
  if (!file) return
  try {
    if (file.size > SINGLE_UPLOAD_THRESHOLD) {
      await chunkedUploadDocument(datasetId.value, file, uploadPartitionId.value || undefined)
    } else {
      await handleUploadDocument(datasetId.value, file, uploadPartitionId.value || undefined)
    }
    // 上传成功后刷新文档列表与知识库详情
    void loadDocuments(datasetId.value, req.value)
    void loadDataset(datasetId.value)
  } catch {
    // 错误提示已由 hook 统一处理
  }
}

const datasetId = computed(() => String(route.params?.dataset_id ?? ''))

// 预览抽屉：文件名仍保留「进入分段管理」的导航语义，另给一个显式预览入口
const previewVisible = ref(false)
const previewDocId = ref<string | null>(null)
const openPreview = (record: Record<string, unknown>) => {
  previewDocId.value = String(record.id || '')
  previewVisible.value = true
}

type DesktopLocalKbApi = {
  pickFiles?: () => Promise<{ ok: boolean; cancelled?: boolean; paths?: string[] }>
  copyLocalKbFile?: (payload: {
    sourcePath: string
    kbId: string
    root?: string
  }) => Promise<{ ok: boolean; path?: string; name?: string; size?: number; error?: string }>
}

const desktopLocalKbApi = (
  window as unknown as { yujianwoDesktop?: DesktopLocalKbApi }
).yujianwoDesktop
const isDesktopEnv = computed(
  () =>
    isDesktopClient() &&
    typeof desktopLocalKbApi?.copyLocalKbFile === 'function',
)
const localImporting = ref(false)

const importLocalFiles = async () => {
  if (!desktopLocalKbApi?.pickFiles || !desktopLocalKbApi?.copyLocalKbFile) {
    Message.error(t('space.datasets.documents.importLocalDesktopOnly'))
    return
  }
  const picked = await desktopLocalKbApi.pickFiles()
  if (!picked?.ok || !picked.paths?.length) return

  localImporting.value = true
  try {
    const finalPaths: string[] = []
    for (const sourcePath of picked.paths) {
      const result = await desktopLocalKbApi.copyLocalKbFile({
        sourcePath,
        kbId: datasetId.value,
        root: dataset.value?.local_root || '',
      })
      if (!result?.ok || !result.path) {
        Message.error(
          getErrorMessage(result?.error, t('space.datasets.documents.importLocalFailed')),
        )
        return
      }
      finalPaths.push(result.path)
    }
    await importLocalKnowledgeDocuments(datasetId.value, finalPaths, uploadPartitionId.value || undefined)
    Message.success(t('space.datasets.documents.importLocalSuccess'))
    void loadDocuments(datasetId.value, req.value)
    void loadDataset(datasetId.value)
  } catch (error) {
    Message.error(
      getErrorMessage(error, t('space.datasets.documents.importLocalFailed')),
    )
  } finally {
    localImporting.value = false
  }
}
const searchWord = computed(() => String(route.query?.search_word ?? ''))
const statusFilter = computed(() => String(route.query?.status ?? ''))
const mediaTypeFilter = computed(() => String(route.query?.media_type ?? ''))
const req = computed(() => {
 return {
 current_page: Number(route.query?.current_page ??1),
 page_size: Number(route.query?.page_size ??20),
 search_word: searchWord.value,
 status: statusFilter.value || undefined,
 media_type: mediaTypeFilter.value || undefined,
 }
})
const hasActiveSearch = computed(
  () => searchWord.value.trim() !== '' || Boolean(statusFilter.value) || Boolean(mediaTypeFilter.value),
)
const statusOptions = computed(() => [
  { value: 'completed', label: t('space.datasets.documents.statuses.completed') },
  { value: 'waiting', label: t('space.datasets.documents.statuses.waiting') },
  { value: 'parsing', label: t('space.datasets.documents.statuses.parsing') },
  { value: 'splitting', label: t('space.datasets.documents.statuses.splitting') },
  { value: 'indexing', label: t('space.datasets.documents.statuses.indexing') },
  { value: 'error', label: t('space.datasets.documents.statuses.error') },
])
const mediaTypeOptions = computed(() => [
  { value: 'document', label: t('space.datasets.detail.material.mediaTypes.document') },
  { value: 'image', label: t('space.datasets.detail.material.mediaTypes.image') },
  { value: 'video', label: t('space.datasets.detail.material.mediaTypes.video') },
  { value: 'audio', label: t('space.datasets.detail.material.mediaTypes.audio') },
])
const handleFilterChange = async (key: 'status' | 'media_type', value: unknown) => {
  await updateRouteQuery({
    [key]: String(value ?? '').trim() || undefined,
    current_page: 1,
    page_size: req.value.page_size,
  })
}
const sortedDocuments = computed(() => {
 return [...documents.value].sort((left, right) => {
 const createdAtDiff = Number(right.created_at ??0) - Number(left.created_at ??0)
 if (createdAtDiff !==0) return createdAtDiff
 return String(right.id ?? '').localeCompare(String(left.id ?? ''))
 })
})

const updateRouteQuery = async (patch: Record<string, string | number | undefined>) => {
 const nextQuery = {
 ...route.query,
 ...patch,
 } as Record<string, string | number | undefined>

 Object.keys(nextQuery).forEach((key) => {
 const value = nextQuery[key]
 if (value === '' || value === undefined) {
 delete nextQuery[key]
 }
 })

 await router.push({
 path: route.path,
 query: nextQuery,
 })
}

/** 正在重新解析的文档 id（按钮 loading 态，防连点） */
const reparsingId = ref('')

/** 重新解析失败文档：重置状态并重派索引任务（I-021） */
const onReparse = async (record: { id: string }) => {
  if (reparsingId.value) return
  reparsingId.value = String(record.id || '')
  try {
    await reparseKnowledgeDocument(datasetId.value, String(record.id || ''))
    Message.success(t('space.datasets.documents.reparseSubmitted'))
    void loadDocuments(datasetId.value, req.value)
  } catch (error: unknown) {
    Message.error(getErrorMessage(error, t('space.datasets.documents.reparseFailed')))
  } finally {
    reparsingId.value = ''
  }
}

const getProcessingStatusLabel = (status: string) => {
  const normalizedStatus = String(status || '').toLowerCase()

  if (normalizedStatus === 'completed') return t('space.datasets.documents.statuses.completed')
  if (normalizedStatus === 'error') return t('space.datasets.documents.statuses.error')
  if (['parsing', 'splitting', 'indexing', 'processing'].includes(normalizedStatus)) {
    return t('space.datasets.documents.statuses.processing')
  }
  if (['waiting', 'pending', 'queued'].includes(normalizedStatus)) {
    return t('space.datasets.documents.statuses.pending')
  }
  return t('space.datasets.documents.statuses.processing')
}

const getProcessingStatusClass = (status: string) => {
 const normalizedStatus = String(status || '').toLowerCase()

 if (normalizedStatus === 'completed') return 'bg-emerald-50 text-emerald-700 border-emerald-200'
 if (normalizedStatus === 'error') return 'bg-red-50 text-red-700 border-red-200'
 if (['waiting', 'pending', 'queued'].includes(normalizedStatus)) {
 return 'bg-surface-2 text-text-2 border-border-c'
 }
 return 'bg-amber-50 text-amber-700 border-amber-200'
}

const getAvailabilityLabel = (record: DocumentRecord) => {
  if (record.status !== 'completed') return t('space.datasets.documents.statuses.unavailable')
  return t('space.datasets.documents.statuses.available')
}

const getAvailabilityClass = (record: DocumentRecord) => {
  if (record.status !== 'completed') return 'bg-surface-2 text-muted border-border-c'
  return 'bg-brand-soft text-brand-text border-border-c'
}

const handleSearch = async (value: string) => {
 await updateRouteQuery({
 search_word: value.trim(),
 current_page:1,
 page_size: req.value.page_size,
 })
}

const handlePageChange = async (page: number) => {
 await updateRouteQuery({
 current_page: page,
 page_size: req.value.page_size,
 search_word: searchWord.value || undefined,
 })
}

const handlePageSizeChange = async (pageSize: number) => {
 await updateRouteQuery({
 current_page:1,
 page_size: pageSize,
 search_word: searchWord.value || undefined,
 })
}

const getDisplayIndex = (rowIndex: number) => {
 return (req.value.current_page -1) * req.value.page_size + rowIndex +1
}

watch(
 searchWord,
 (value) => {
 searchInput.value = value
 },
 { immediate: true },
)

watch(
 datasetId,
 (value) => {
 if (!value) return
 void loadDataset(value)
 uploadPartitionId.value = ''
 void loadPartitions()
 },
 { immediate: true },
)

watch(
 () => [
  datasetId.value,
  req.value.current_page,
  req.value.page_size,
  req.value.search_word,
  req.value.status,
  req.value.media_type,
 ] as const,
 ([value]) => {
 if (!value) return
 void loadDocuments(value, req.value)
 },
 { immediate: true },
)
</script>

<template>
 <AppPageScroll class="bg-surface-2" padding="lg">
 <div
 class="flex min-h-full flex-col overflow-clip rounded-2xl border border-border-c bg-surface shadow-sm"
 >
 <div class="border-b border-border-c px-5 py-4">
 <div class="flex flex-col gap-2">
 <div class="flex flex-col gap-2 lg:flex-row lg:items-start lg:justify-between flex-wrap">
 <div class="flex min-w-0 items-start gap-3">
 <router-link :to="{ name: 'my-knowledge' }">
 <a-button size="mini" type="text" class="mt-1 !text-text-2">
 <template #icon>
 <icon-left />
 </template>
 </a-button>
 </router-link>
 <a-avatar :size="52" shape="square" class="rounded-xl" :image-url="dataset.icon" />
 <div class="min-w-0 flex-1 space-y-2">
 <a-skeleton-line v-if="!dataset?.name" :widths="[160]" />
 <div v-else class="line-clamp-1 text-xl font-semibold tracking-tight text-text">
 {{ dataset.name }}
 </div>
 <div class="flex flex-wrap items-center gap-2">
 <a-tag class="!m-0 rounded-full border border-border-c bg-surface-2 px-2.5 py-0.5 text-text-2">
 {{ dataset.character_count ||0 }} {{ t('space.datasets.documents.columns.characterCount') }}
 </a-tag>
 <a-tag class="!m-0 rounded-full border border-border-c bg-surface-2 px-2.5 py-0.5 text-text-2">
 {{ dataset.document_count ||0 }} {{ t('space.datasets.documents.columns.documentCount') }}
 </a-tag>
 </div>
 </div>
 </div>
 <div class="flex flex-col gap-2 lg:items-end">
 <div class="flex flex-wrap items-center justify-end gap-3">
 <a-select
 v-if="partitions.length > 0"
 v-model="uploadPartitionId"
 size="small"
 class="w-[150px]"
 >
  <a-option value="">{{ t('space.datasets.documents.noPartition') }}</a-option>
  <a-option v-for="part in partitions" :key="part.id" :value="part.id">
    {{ part.parent_id ? '↳ ' : '' }}{{ part.name }}
  </a-option>
 </a-select>
 <a-button
 v-if="dataset?.storage_location === 'local' && isDesktopEnv"
 type="primary"
 class="rounded-xl px-4"
 :loading="localImporting"
 @click="importLocalFiles"
 >
 <template #icon>
 <icon-upload />
 </template>
 {{ t('space.datasets.documents.importLocal') }}
 </a-button>
 <a-button
 v-else
 type="primary"
 class="rounded-xl px-4"
 :loading="resolvedUploadLoading"
 @click="triggerFileInput"
 >
 <template #icon>
 <icon-upload />
 </template>
 {{ t('space.datasets.documents.addFile') }}
 </a-button>
 <a-button class="rounded-xl border-border-c bg-surface px-4 !text-text-2" @click="hitModalVisible = true">
 {{ t('space.datasets.documents.recallTest') }}
 </a-button>
 </div>
 <div v-if="chunkedUploadLoading" class="flex items-center gap-2 self-end text-xs text-text-2">
 <a-progress
 :percent="chunkedUploadProgress.percent / 100"
 :show-text="false"
 class="!w-[160px]"
 />
 <span>{{ uploadProgressText }}</span>
 </div>
 <div class="flex flex-wrap items-center gap-2 self-end">
  <a-select
   :model-value="statusFilter || undefined"
   size="small"
   allow-clear
   class="w-[132px]"
   :placeholder="t('space.datasets.detail.material.filterStatusPlaceholder')"
   @change="(val: unknown) => handleFilterChange('status', val)"
  >
   <a-option v-for="opt in statusOptions" :key="opt.value" :value="opt.value">
    {{ opt.label }}
   </a-option>
  </a-select>
  <a-select
   :model-value="mediaTypeFilter || undefined"
   size="small"
   allow-clear
   class="w-[132px]"
   :placeholder="t('space.datasets.detail.material.filterMediaTypePlaceholder')"
   @change="(val: unknown) => handleFilterChange('media_type', val)"
  >
   <a-option v-for="opt in mediaTypeOptions" :key="opt.value" :value="opt.value">
    {{ opt.label }}
   </a-option>
  </a-select>
  <div
   class="relative h-8 w-[220px] max-w-full rounded-xl border border-border-strong bg-surface transition focus-within:border-brand focus-within:shadow-sm hover:border-border-strong"
  >
  <input
  v-model="searchInput"
  type="text"
 :placeholder="t('space.datasets.documents.searchPlaceholder')"
  class="h-full w-full border-0 bg-transparent pl-3 pr-9 text-sm text-text-2 outline-hidden placeholder:text-muted"
  @keydown.enter="handleSearch(searchInput)"
  />
  <button
  type="button"
  class="absolute right-1.5 top-1/2 inline-flex h-5 w-5 -translate-y-1/2 items-center justify-center rounded-full text-muted transition hover:bg-surface-2 hover:text-brand-text"
  @click="handleSearch(searchInput)"
  >
 <svg
 class="h-4 w-4"
 viewBox="0 0 20 20"
 fill="none"
 xmlns="http://www.w3.org/2000/svg"
 aria-hidden="true"
 >
 <path
 d="M8.75 3.75a5 5 0 1 0 0 10a5 5 0 0 0 0-10Zm0-1.5a6.5 6.5 0 1 1 0 13a6.5 6.5 0 0 1 0-13Zm4.56 11.12a.75.75 0 0 1 1.06 0l2.41 2.41a.75.75 0 1 1-1.06 1.06l-2.41-2.41a.75.75 0 0 1 0-1.06Z"
 fill="currentColor"
  />
  </svg>
  </button>
  </div>
 </div>
 </div>
 </div>
 </div>
 </div>

 <div class="min-h-0 flex-1 pb-4">
 <AppTableScroll>
<a-table
 row-key="id"
 hoverable
 :pagination="{
 total: paginator.total_record,
 current: paginator.current_page,
 defaultCurrent:1,
 pageSize: paginator.page_size,
 defaultPageSize:20,
 showTotal: true,
 showPageSize: true,
 pageSizeOptions: [10,20,50,100],
 }"
 :loading="loading"
 :data="sortedDocuments"
 :bordered="{ wrapper: false }"
 :scroll="{ x: 1000 }"
 @page-change="handlePageChange"
 @page-size-change="handlePageSizeChange"
 >
 <template #columns>
 <a-table-column
 :title="t('space.datasets.documents.columns.index')"
 data-index="position"
 align="center"
 :width="80"
 header-cell-class="!bg-surface-2 !text-text"
 cell-class="bg-transparent text-text-2"
 >
 <template #cell="{ rowIndex }">
 <div class="font-mono text-sm font-semibold text-muted">
 {{ getDisplayIndex(rowIndex) }}
 </div>
 </template>
 </a-table-column>
 <a-table-column
 :title="t('space.datasets.documents.columns.document')"
 data-index="name"
 align="center"
 :width="320"
 header-cell-class="!bg-surface-2 !text-text"
 cell-class="bg-transparent text-text-2"
 >
  <template #cell="{ record }">
 <div class="mx-auto min-w-0 max-w-[240px] text-center">
  <router-link
  :to="{
  name: 'space-datasets-documents-segments-list',
 params: {
 dataset_id: datasetId,
 document_id: record.id as string,
 },
 }"
 class="block truncate font-medium text-text-2 transition hover:text-brand-text"
  >
  {{ record.name }}
  </router-link>
 </div>
 </template>
 </a-table-column>
 <a-table-column
 :title="t('space.datasets.documents.columns.characterCount')"
 data-index="character_count"
 align="center"
 :width="110"
 header-cell-class="!bg-surface-2 !text-text"
 cell-class="bg-transparent text-text-2"
 >
 <template #cell="{ record }">
 {{ (record.character_count /1000).toFixed(1) }}k
 </template>
 </a-table-column>
 <a-table-column
 :title="t('space.datasets.documents.columns.processingStatus')"
 data-index="status"
 align="center"
 :width="140"
 header-cell-class="!bg-surface-2 !text-text"
 cell-class="bg-transparent text-text-2"
 >
 <template #cell="{ record }">
 <div class="flex flex-col items-center gap-1">
 <a-tooltip v-if="record.status === 'error' && record.error" :content="record.error">
 <div
 class="mx-auto inline-flex items-center rounded-full border px-3 py-1 text-xs font-semibold"
 :class="getProcessingStatusClass(record.status)"
 >
 {{ getProcessingStatusLabel(record.status) }}
 </div>
 </a-tooltip>
 <div
 v-else
 class="mx-auto inline-flex items-center rounded-full border px-3 py-1 text-xs font-semibold"
 :class="getProcessingStatusClass(record.status)"
 >
 {{ getProcessingStatusLabel(record.status) }}
 </div>
 <button
 v-if="record.status === 'error'"
 type="button"
 class="text-xs text-primary hover:underline disabled:opacity-50"
 :disabled="reparsingId === record.id"
 @click="onReparse(record)"
 >
 {{ reparsingId === record.id ? t('space.datasets.documents.reparsing') : t('space.datasets.documents.reparse') }}
 </button>
 </div>
 </template>
 </a-table-column>
 <a-table-column
 :title="t('space.datasets.documents.columns.enabledStatus')"
 data-index="enabled"
 align="center"
 :width="130"
 header-cell-class="!bg-surface-2 !text-text"
 cell-class="bg-transparent text-text-2"
 >
 <template #cell="{ record }">
 <div
 class="mx-auto inline-flex items-center rounded-full border px-3 py-1 text-xs font-semibold"
 :class="getAvailabilityClass(record)"
 >
 {{ getAvailabilityLabel(record) }}
 </div>
 </template>
 </a-table-column>
 <a-table-column
 :title="t('space.datasets.documents.columns.uploadedAt')"
 data-index="created_at"
 align="center"
 :width="180"
 header-cell-class="!bg-surface-2 !text-text"
 cell-class="bg-transparent text-text-2"
 >
 <template #cell="{ record }">
 <div class="text-center text-sm text-text-2">
 {{ formatTimestampLong(record.created_at) }}
 </div>
 </template>
 </a-table-column>
 <a-table-column
 :title="t('space.datasets.documents.columns.actions')"
 data-index="operator"
 align="center"
 :width="160"
 header-cell-class="!bg-surface-2 !text-text"
 cell-class="bg-transparent text-text-2"
 >
 <template #cell="{ record }">
 <div class="flex items-center justify-center gap-1">
 <a-button
 type="text"
 size="mini"
 class="!text-brand-text hover:!text-brand-text"
 @click.stop="openPreview(record)"
 >
 {{ t('space.datasets.documents.preview') }}
 </a-button>
 <a-button
 type="text"
 size="mini"
 class="!text-red-600 hover:!text-red-700"
 @click.stop="() => handleDelete(record)"
 >
 {{ t('common.actions.delete') }}
 </a-button>
 </div>
 </template>
 </a-table-column>
 </template>

 <template #empty>
 <a-empty
   :description="
     hasActiveSearch
       ? t('space.datasets.documents.empty.matched')
       : t('space.datasets.documents.empty.none')
   "
 />
 </template>
 </a-table>
 </AppTableScroll>
 </div>
 </div>

 <hit-testing-modal v-model:visible="hitModalVisible" :dataset_id="datasetId" />
 <!-- 隐藏的文件选择器，由上传按钮触发 -->
 <input
 ref="fileInputRef"
 type="file"
 accept=".txt,.md,.markdown,.pdf,.docx,.doc,.csv,.mp4,.mov,.avi,.mkv,.webm,.mp3,.wav,.m4a,.aac,.flac"
 class="hidden"
 @change="handleFileChange"
 />

 <!-- 删除文档确认（进入回收站 + 选择留存天数） -->
 <RecycleBinDeleteModal
   :visible="deleteTarget !== null"
   :title="t('common.actions.delete')"
   :resource-name="deleteTarget?.name"
   :loading="deleteLoading"
   :hint="t('userRecycleBin.deleteHint')"
   @update:visible="(v) => !v && (deleteTarget = null)"
   @confirm="confirmDelete"
 >
   <p class="text-sm text-muted">
     {{ deleteTarget ? t('space.datasets.documents.deleteContent', { name: deleteTarget.name }) : '' }}
   </p>
 </RecycleBinDeleteModal>

  <!-- 文档预览抽屉（复用素材预览面板，避免第二套预览实现） -->
  <MaterialDetailDrawer
    v-model:visible="previewVisible"
    :knowledge-base-id="datasetId"
    :document-id="previewDocId"
  />
 </AppPageScroll>
</template>

<style scoped>
:deep(.arco-table-pagination) {
 padding: 16px 20px 20px;
}
</style>
