<template>
  <div class="m2-page">
    <IosNavBar :title="String(kb?.name || '') || t('mobile.knowledge.detailTitle')" back-to="/m/knowledge">
      <template #right>
        <IosButton
          size="sm"
          variant="plain"
          data-test="switch-kb"
          @click="openSwitchSheet"
        >
          {{ t('mobile.knowledge.switchBase') }}
        </IosButton>
        <IosButton
          size="sm"
          variant="tinted"
          :loading="uploading"
          data-test="upload-doc"
          @click="triggerFileInput"
        >
          {{ uploading ? t('mobile.knowledge.uploading') : t('mobile.knowledge.upload') }}
        </IosButton>
      </template>
    </IosNavBar>

    <div class="m2-body">
      <IosCard pad>
        <div class="mk-head">
          <div class="mk-head__main">
            <div class="mk-head__name">{{ kb?.name || '—' }}</div>
            <div v-if="kb?.description" class="mk-head__desc">{{ kb.description }}</div>
          </div>
          <div class="mk-head__stats">
            <span>{{ kb?.document_count || 0 }} {{ t('mobile.knowledge.docs') }}</span>
            <span>{{ kb?.character_count || 0 }} {{ t('mobile.knowledge.charUnit') }}</span>
          </div>
        </div>
      </IosCard>

      <IosField
        v-model="searchWord"
        inputmode="search"
        :placeholder="t('mobile.knowledge.searchDocs')"
      />

      <IosSegmented v-model="mediaType" :options="mediaTypeOptions" />

      <div class="mk-filter-row">
        <IosButton size="sm" variant="gray" data-test="status-filter" @click="statusSheetVisible = true">
          {{ statusFilterLabel }}
        </IosButton>
        <IosButton
          v-if="partitions.length > 0"
          size="sm"
          variant="gray"
          data-test="partition-filter"
          @click="partitionSheetVisible = true"
        >
          {{ partitionFilterLabel }}
        </IosButton>
      </div>

      <p v-if="loading && docs.length === 0" class="mk-hint">{{ t('mobile.common.loading') }}</p>

      <IosList v-else-if="docs.length">
        <IosListRow
          v-for="doc in docs"
          :key="String(doc.id || '')"
          clickable
          :label="String(doc.name || '')"
          :description="docSubtitle(doc)"
          :value="`${doc.character_count || 0} ${t('mobile.knowledge.charUnit')}`"
          chevron
          @click="openDoc(String(doc.id))"
        >
          <template #icon>
            <icon-file class="ios-row__icon" />
          </template>
        </IosListRow>
      </IosList>

      <IosEmpty
        v-else-if="!loading"
        :title="
          searchWord.trim() || mediaType !== 'all' || statusFilter || partitionFilter
            ? t('mobile.knowledge.emptyDocsSearch')
            : t('mobile.knowledge.emptyDocs')
        "
      />

      <div v-if="hasMore" class="mk-more">
        <IosButton size="sm" variant="tinted" :loading="loading" @click="loadDocs(false)">
          {{ t('mobile.knowledge.loadMore') }}
        </IosButton>
      </div>
    </div>

    <input
      ref="fileInputRef"
      type="file"
      multiple
      class="mk-hidden"
      accept=".txt,.md,.markdown,.pdf,.docx,.doc,.csv,.xls,.xlsx,.html,.json,.mp4,.mov,.avi,.mkv,.webm,.mp3,.wav,.m4a,.aac,.flac,.jpg,.jpeg,.png,.webp,.gif,.svg"
      @change="handleFileChange"
    />

    <!-- 切换知识库 -->
    <IosSheet v-model:visible="switchSheetVisible" :title="t('mobile.knowledge.switchBase')">
      <IosList v-if="allBases.length">
        <IosListRow
          v-for="item in allBases"
          :key="item.id"
          clickable
          :label="item.name"
          :value="`${item.document_count || 0} ${t('mobile.knowledge.docs')}`"
          :description="String(item.id) === String(datasetId) ? t('mobile.knowledge.current') : ''"
          chevron
          @click="switchBase(item.id)"
        />
      </IosList>
      <IosEmpty v-else :title="t('mobile.knowledge.empty')" />
    </IosSheet>

    <!-- 状态筛选 -->
    <IosSheet v-model:visible="statusSheetVisible" :title="t('mobile.knowledge.statusFilter')">
      <IosList>
        <IosListRow
          v-for="opt in statusOptions"
          :key="opt.value || 'all'"
          clickable
          :label="opt.label"
          :value="statusFilter === opt.value ? '✓' : ''"
          @click="selectStatus(opt.value)"
        />
      </IosList>
    </IosSheet>

    <!-- 分区筛选 -->
    <IosSheet v-model:visible="partitionSheetVisible" :title="t('mobile.knowledge.partition')">
      <IosList>
        <IosListRow
          clickable
          :label="t('mobile.knowledge.allPartitions')"
          :value="partitionFilter === '' ? '✓' : ''"
          @click="selectPartition('')"
        />
        <IosListRow
          v-for="part in partitions"
          :key="part.id"
          clickable
          :label="(part.parent_id ? '↳ ' : '') + part.name"
          :value="partitionFilter === part.id ? '✓' : ''"
          @click="selectPartition(part.id)"
        />
      </IosList>
    </IosSheet>

    <!-- 素材详情 -->
    <IosSheet v-model:visible="docSheetVisible" :title="String(activeDoc?.name || '') || t('mobile.knowledge.detailSheetTitle')">
      <div class="mk-doc">
        <div class="mk-doc__meta">
          <span>{{ activeDoc?.status || '' }}</span>
          <span>{{ activeDoc?.character_count || 0 }} {{ t('mobile.knowledge.charUnit') }}</span>
        </div>
        <div class="mk-doc__actions">
          <IosButton
            v-if="previewArtifact"
            size="sm"
            variant="tinted"
            @click="docPreviewVisible = true"
          >
            {{ t('mobile.knowledge.preview') }}
          </IosButton>
          <IosButton
            v-if="activeDoc?.status === 'error'"
            size="sm"
            variant="gray"
            :loading="reparsing"
            @click="reparseActiveDoc"
          >
            {{ t('space.datasets.documents.reparse') }}
          </IosButton>
          <IosButton size="sm" variant="destructive" :loading="deletingDoc" @click="confirmDeleteDoc">
            {{ t('mobile.knowledge.deleteDoc') }}
          </IosButton>
        </div>
        <div v-if="segments.length" class="mk-segments">
          <p class="mk-segments__title">{{ t('mobile.knowledge.segments') }}</p>
          <div
            v-for="(seg, index) in segments"
            :key="String(seg.id || index)"
            class="mk-segment"
          >
            <div class="mk-segment__meta">
              <span v-if="seg.start_sec !== undefined">
                {{ formatSec(Number(seg.start_sec || 0)) }} ~ {{ formatSec(Number(seg.end_sec || 0)) }}
              </span>
              <span v-if="seg.speaker_index">
                {{ t('space.datasets.detail.material.speaker', { n: seg.speaker_index }) }}
              </span>
            </div>
            <p class="mk-segment__text">{{ seg.content }}</p>
          </div>
        </div>
        <p v-else class="mk-hint">{{ t('space.datasets.detail.material.noSegments') }}</p>
      </div>
    </IosSheet>

    <MobileArtifactPreview v-model:visible="docPreviewVisible" :artifact="previewArtifact" />
  </div>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { Message, Modal } from '@arco-design/web-vue'
import {
  IosButton,
  IosCard,
  IosEmpty,
  IosField,
  IosList,
  IosListRow,
  IosNavBar,
  IosSegmented,
  IosSheet,
} from './components/ios'
import MobileArtifactPreview, { type MobileArtifact } from './MobileArtifactPreview.vue'
import {
  deleteKnowledgeDocument,
  getKnowledgeBase,
  getKnowledgeDocumentsWithPage,
  getKnowledgeSegmentsWithPage,
  getPartitions,
  reparseKnowledgeDocument,
  uploadKnowledgeDocument,
} from '@/shared/services/knowledge-base'
import { SINGLE_UPLOAD_THRESHOLD, uploadFileChunked } from '@/shared/services/chunked-upload'
import { getKnowledgeBasesWithPage } from '@/shared/services/knowledge-base'
import { getErrorMessage } from '@/shared/utils/error'

type KbRecord = Record<string, unknown>
type DocRecord = Record<string, unknown>
type SegmentRecord = Record<string, unknown>

const route = useRoute()
const router = useRouter()
const { t } = useI18n()

const datasetId = computed(() => String(route.params?.dataset_id || ''))
const kb = ref<KbRecord | null>(null)
const docs = ref<DocRecord[]>([])
const partitions = ref<Array<{ id: string; name: string; parent_id?: string }>>([])
const loading = ref(false)
const paginator = ref({ current_page: 1, total_page: 0 })
const hasMore = computed(() => paginator.value.current_page < paginator.value.total_page)

const searchWord = ref('')
const mediaType = ref('all')
const statusFilter = ref('')
const partitionFilter = ref('')
let searchTimer: ReturnType<typeof setTimeout> | undefined
let pollTimer: ReturnType<typeof setInterval> | undefined

const statusSheetVisible = ref(false)
const partitionSheetVisible = ref(false)
const switchSheetVisible = ref(false)
const allBases = ref<Array<{ id: string; name: string; document_count?: number }>>([])

const fileInputRef = ref<HTMLInputElement | null>(null)
const uploading = ref(false)

const docSheetVisible = ref(false)
const activeDoc = ref<DocRecord | null>(null)
const segments = ref<SegmentRecord[]>([])
const docPreviewVisible = ref(false)
const previewArtifact = ref<MobileArtifact | null>(null)
const reparsing = ref(false)
const deletingDoc = ref(false)

const mediaTypeOptions = computed(() => [
  { value: 'all', label: t('mobile.knowledge.mediaType.all') },
  { value: 'document', label: t('mobile.knowledge.mediaType.document') },
  { value: 'image', label: t('mobile.knowledge.mediaType.image') },
  { value: 'video', label: t('mobile.knowledge.mediaType.video') },
  { value: 'audio', label: t('mobile.knowledge.mediaType.audio') },
])

const statusOptions = computed(() => [
  { value: '', label: t('mobile.knowledge.allStatus') },
  { value: 'completed', label: t('mobile.knowledge.status.completed') },
  { value: 'waiting', label: t('mobile.knowledge.status.waiting') },
  { value: 'parsing', label: t('mobile.knowledge.status.parsing') },
  { value: 'splitting', label: t('mobile.knowledge.status.splitting') },
  { value: 'indexing', label: t('mobile.knowledge.status.indexing') },
  { value: 'error', label: t('mobile.knowledge.status.error') },
])

const statusFilterLabel = computed(() => {
  const found = statusOptions.value.find((item) => item.value === statusFilter.value)
  return `${t('mobile.knowledge.statusFilter')}: ${found?.label || t('mobile.knowledge.allStatus')}`
})

const partitionFilterLabel = computed(() => {
  if (!partitionFilter.value) return t('mobile.knowledge.allPartitions')
  const found = partitions.value.find((item) => item.id === partitionFilter.value)
  return found?.name || t('mobile.knowledge.partition')
})

const statusLabel = (status: unknown) => {
  const normalized = String(status || '').toLowerCase()
  const key = `mobile.knowledge.status.${normalized}`
  const label = t(key)
  return label === key ? normalized : label
}

const docSubtitle = (doc: DocRecord) => {
  const type = String(doc.media_type || 'document')
  const typeLabel = t(`mobile.knowledge.mediaType.${type}`)
  return `${typeLabel} · ${statusLabel(doc.status)}`
}

const formatSec = (sec: number) => {
  const total = Math.max(0, Math.floor(Number(sec) || 0))
  return `${Math.floor(total / 60)
    .toString()
    .padStart(2, '0')}:${(total % 60).toString().padStart(2, '0')}`
}

const hasProcessing = computed(() =>
  docs.value.some((doc) =>
    ['waiting', 'pending', 'parsing', 'splitting', 'indexing'].includes(
      String(doc.status || '').toLowerCase(),
    ),
  ),
)

watch(hasProcessing, (processing) => {
  if (processing && pollTimer === undefined) {
    pollTimer = setInterval(() => {
      if (datasetId.value) void loadDocs(true)
    }, 3000)
  } else if (!processing && pollTimer !== undefined) {
    clearInterval(pollTimer)
    pollTimer = undefined
  }
})

const stopPolling = () => {
  if (pollTimer !== undefined) {
    clearInterval(pollTimer)
    pollTimer = undefined
  }
}
onUnmounted(stopPolling)

const loadKb = async () => {
  if (!datasetId.value) return
  try {
    const resp = await getKnowledgeBase(datasetId.value)
    kb.value = (resp.data || null) as KbRecord | null
  } catch {
    kb.value = null
  }
  try {
    const resp = await getPartitions(datasetId.value)
    partitions.value = (resp.data || []) as Array<{ id: string; name: string; parent_id?: string }>
  } catch {
    partitions.value = []
  }
}

const loadDocs = async (reset = true) => {
  if (!datasetId.value || loading.value) return
  loading.value = true
  const page = reset ? 1 : paginator.value.current_page + 1
  try {
    const resp = await getKnowledgeDocumentsWithPage(datasetId.value, {
      current_page: page,
      page_size: 20,
      search_word: searchWord.value.trim(),
      partition_id: partitionFilter.value || undefined,
      status: statusFilter.value || undefined,
      media_type: mediaType.value === 'all' ? undefined : mediaType.value,
    })
    const data = resp.data as {
      list?: DocRecord[]
      paginator?: { current_page?: number; total_page?: number }
    }
    const list = data?.list || []
    docs.value = reset ? list : [...docs.value, ...list]
    paginator.value = {
      current_page: Number(data?.paginator?.current_page ?? page),
      total_page: Number(data?.paginator?.total_page ?? 0),
    }
  } catch (error) {
    if (reset) docs.value = []
    Message.error(getErrorMessage(error, t('mobile.knowledge.loadFailed')))
  } finally {
    loading.value = false
  }
}

const selectStatus = (value: string) => {
  statusFilter.value = value
  statusSheetVisible.value = false
  void loadDocs(true)
}

const selectPartition = (value: string) => {
  partitionFilter.value = value
  partitionSheetVisible.value = false
  void loadDocs(true)
}

const openSwitchSheet = async () => {
  switchSheetVisible.value = true
  try {
    const resp = await getKnowledgeBasesWithPage(1, 50, '')
    allBases.value = ((resp.data?.list || []) as Array<Record<string, unknown>>).map((item) => ({
      id: String(item.id || ''),
      name: String(item.name || ''),
      document_count: Number(item.document_count || 0),
    }))
  } catch {
    allBases.value = []
  }
}

const switchBase = (id: string) => {
  switchSheetVisible.value = false
  if (String(id) === String(datasetId.value)) return
  void router.replace({ name: 'mobile-knowledge-detail', params: { dataset_id: id } })
}

const triggerFileInput = () => {
  if (uploading.value) return
  fileInputRef.value?.click()
}

const handleFileChange = async (event: Event) => {
  const target = event.target as HTMLInputElement
  const files = Array.from(target.files || [])
  target.value = ''
  if (!files.length || !datasetId.value) return
  uploading.value = true
  try {
    for (const file of files) {
      if (file.size > SINGLE_UPLOAD_THRESHOLD) {
        await uploadFileChunked(datasetId.value, file)
      } else {
        await uploadKnowledgeDocument(datasetId.value, file)
      }
    }
    Message.success(t('mobile.knowledge.uploadSuccess'))
    await Promise.all([loadDocs(true), loadKb()])
  } catch (error) {
    Message.error(getErrorMessage(error, t('mobile.knowledge.uploadFailed')))
  } finally {
    uploading.value = false
  }
}

const openDoc = async (docId: string) => {
  if (!datasetId.value) return
  const found = docs.value.find((item) => String(item.id) === docId) || null
  activeDoc.value = found
  segments.value = []
  previewArtifact.value = null
  docSheetVisible.value = true
  try {
    const segResp = await getKnowledgeSegmentsWithPage(datasetId.value, docId, {
      current_page: 1,
      page_size: 50,
      search_word: '',
    })
    const data = segResp.data as { list?: SegmentRecord[] }
    segments.value = data?.list || []
  } catch {
    segments.value = []
  }
  const playbackUrl = String(found?.playback_url || '')
  const frameUrl = String(segments.value.find((seg) => seg.frame_url)?.frame_url || found?.frame_url || '')
  const name = String(found?.name || '')
  const url = playbackUrl || frameUrl
  if (url) {
    previewArtifact.value = {
      name,
      url,
      extension: name.includes('.') ? name.split('.').pop() || '' : '',
    }
  }
}

const reparseActiveDoc = async () => {
  if (!datasetId.value || !activeDoc.value || reparsing.value) return
  reparsing.value = true
  try {
    await reparseKnowledgeDocument(datasetId.value, String(activeDoc.value.id))
    Message.success(t('space.datasets.documents.reparseSubmitted'))
    await loadDocs(true)
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.documents.reparseFailed')))
  } finally {
    reparsing.value = false
  }
}

const confirmDeleteDoc = () => {
  if (!datasetId.value || !activeDoc.value) return
  Modal.confirm({
    title: t('mobile.knowledge.deleteDocConfirmTitle'),
    content: t('mobile.knowledge.deleteDocConfirmContent'),
    okText: t('mobile.knowledge.deleteDoc'),
    cancelText: t('common.actions.cancel'),
    onOk: async () => {
      deletingDoc.value = true
      try {
        await deleteKnowledgeDocument(datasetId.value, String(activeDoc.value?.id))
        Message.success(t('mobile.knowledge.deleteSuccess'))
        docSheetVisible.value = false
        activeDoc.value = null
        await Promise.all([loadDocs(true), loadKb()])
      } catch (error) {
        Message.error(getErrorMessage(error, t('mobile.knowledge.deleteFailed')))
      } finally {
        deletingDoc.value = false
      }
    },
  })
}

watch(
  () => route.params?.dataset_id,
  () => {
    stopPolling()
    searchWord.value = ''
    mediaType.value = 'all'
    statusFilter.value = ''
    partitionFilter.value = ''
    docs.value = []
    paginator.value = { current_page: 1, total_page: 0 }
    if (!datasetId.value) return
    void loadKb()
    void loadDocs(true)
  },
  { immediate: true },
)

watch([searchWord, mediaType], () => {
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => void loadDocs(true), 300)
})
</script>

<style scoped>
.mk-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.mk-head__main {
  min-width: 0;
  flex: 1;
}
.mk-head__name {
  font-size: 17px;
  font-weight: 600;
  color: var(--ios-label, var(--aicss-text));
}
.mk-head__desc {
  margin-top: 4px;
  font-size: 13px;
  color: var(--ios-label-2, var(--aicss-muted));
  word-break: break-word;
}
.mk-head__stats {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
  font-size: 12px;
  color: var(--ios-label-2, var(--aicss-muted));
  white-space: nowrap;
}
.mk-filter-row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.mk-hint {
  padding: 20px 0;
  text-align: center;
  font-size: 13px;
  color: var(--ios-label-2, var(--aicss-muted));
}
.mk-more {
  display: flex;
  justify-content: center;
  padding: 12px 0;
}
.mk-hidden {
  display: none;
}
.mk-doc {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-bottom: 12px;
}
.mk-doc__meta {
  display: flex;
  gap: 12px;
  font-size: 13px;
  color: var(--ios-label-2, var(--aicss-muted));
}
.mk-doc__actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.mk-segments {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 55vh;
  overflow-y: auto;
}
.mk-segments__title {
  font-size: 13px;
  font-weight: 600;
  color: var(--ios-label-2, var(--aicss-muted));
}
.mk-segment {
  padding: 10px;
  border-radius: 10px;
  background: var(--ios-fill, var(--aicss-surface-2));
}
.mk-segment__meta {
  display: flex;
  gap: 8px;
  font-size: 12px;
  color: var(--ios-label-2, var(--aicss-muted));
}
.mk-segment__text {
  margin-top: 4px;
  font-size: 14px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--ios-label, var(--aicss-text));
}
</style>
