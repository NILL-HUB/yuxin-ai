<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useGetKnowledgeDocumentsWithPage } from '@/user/hooks/use-knowledge-base'
import { listKnowledgeImageGroups } from '@/shared/services/knowledge-base'
import { formatTimestampDate, formatTimestampLong } from '@/shared/utils/time-formatter'

const props = defineProps<{ knowledgeBaseId: string; partitionId: string }>()
const emit = defineEmits<{ (e: 'open', documentId: string): void }>()
const { t } = useI18n()

/** 状态语义化：表格此前直接渲染原始英文值（2026-11-24 复核发现 I-035） */
const processingStatusLabel = (status: string) => {
  const normalized = String(status || '').toLowerCase()
  if (normalized === 'completed') return t('space.datasets.documents.statuses.completed')
  if (normalized === 'error') return t('space.datasets.documents.statuses.error')
  if (normalized === 'waiting' || normalized === 'pending') {
    return t('space.datasets.documents.statuses.pending')
  }
  return t('space.datasets.documents.statuses.processing')
}

const viewMode = ref<'grid' | 'table'>('grid')
const searchWord = ref('')
const statusFilter = ref<string>('')
const mediaTypeFilter = ref<string>('')
const imageGroupFilter = ref<string>('')
const imageGroups = ref<Array<{ id: string; name: string }>>([])
const loadImageGroups = async (kb: string) => {
  if (!kb) {
    imageGroups.value = []
    return
  }
  try {
    const resp = await listKnowledgeImageGroups(kb)
    imageGroups.value = (resp.data || []) as Array<{ id: string; name: string }>
  } catch {
    imageGroups.value = []
  }
}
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
const { loading, documents, paginator, loadDocuments } = useGetKnowledgeDocumentsWithPage()

const mediaIcon = (mediaType?: string) => {
  const map: Record<string, string> = {
    document: 'icon-file',
    image: 'icon-image',
    video: 'icon-video',
    audio: 'icon-audio',
  }
  return map[String(mediaType || 'document')] || 'icon-file'
}

const statusText = (status?: string) => {
  const key = `space.datasets.documents.statuses.${String(status || 'pending')}`
  return t(key)
}

const loadCurrent = (kb: string) =>
  loadDocuments(kb, {
    current_page: 1,
    page_size: 50,
    search_word: searchWord.value.trim(),
    partition_id: props.partitionId || undefined,
    status: statusFilter.value || undefined,
    media_type: mediaTypeFilter.value || undefined,
    image_group_id: imageGroupFilter.value || undefined,
  })

watch(
  () => [
    props.knowledgeBaseId,
    props.partitionId,
    searchWord.value,
    statusFilter.value,
    mediaTypeFilter.value,
    imageGroupFilter.value,
  ] as const,
  ([kb]) => {
    if (!kb) return
    void loadCurrent(kb)
  },
  { immediate: true },
)

watch(
  () => props.knowledgeBaseId,
  (kb) => {
    imageGroupFilter.value = ''
    void loadImageGroups(kb)
  },
  { immediate: true },
)

let pollTimer: number | null = null
const hasProcessing = computed(() =>
  documents.value.some((doc) =>
    ['waiting', 'pending', 'parsing', 'splitting', 'indexing'].includes(
      String((doc as Record<string, unknown>).status || '').toLowerCase(),
    ),
  ),
)
watch(hasProcessing, (processing) => {
  if (processing && pollTimer === null) {
    pollTimer = window.setInterval(() => {
      if (props.knowledgeBaseId) void loadCurrent(props.knowledgeBaseId)
    }, 3000)
  } else if (!processing && pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
})
onUnmounted(() => {
  if (pollTimer !== null) window.clearInterval(pollTimer)
})

const paginationConfig = computed(() => ({
  total: paginator.value.total_record,
  current: paginator.value.current_page,
  pageSize: paginator.value.page_size,
  showTotal: true,
  showPageSize: true,
  pageSizeOptions: [20, 50],
}))
</script>

<template>
  <div class="flex h-full min-h-0 flex-col">
    <div class="flex flex-wrap items-center justify-between gap-3 pb-3">
      <div class="flex flex-wrap items-center gap-2">
        <a-input
          v-model="searchWord"
          :placeholder="t('space.datasets.detail.material.searchPlaceholder')"
          allow-clear
          class="!w-[200px]"
        />
        <a-select
          v-model="statusFilter"
          size="small"
          allow-clear
          class="!w-[132px]"
          :placeholder="t('space.datasets.detail.material.filterStatusPlaceholder')"
        >
          <a-option v-for="opt in statusOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
        <a-select
          v-model="mediaTypeFilter"
          size="small"
          allow-clear
          class="!w-[132px]"
          :placeholder="t('space.datasets.detail.material.filterMediaTypePlaceholder')"
        >
          <a-option v-for="opt in mediaTypeOptions" :key="opt.value" :value="opt.value">
            {{ opt.label }}
          </a-option>
        </a-select>
        <a-select
          v-if="imageGroups.length > 0"
          v-model="imageGroupFilter"
          size="small"
          allow-clear
          class="!w-[150px]"
          :placeholder="t('space.datasets.detail.material.filterImageGroupPlaceholder')"
        >
          <a-option v-for="group in imageGroups" :key="group.id" :value="group.id">
            {{ group.name }}
          </a-option>
        </a-select>
      </div>
      <a-radio-group v-model="viewMode" type="button" size="mini">
        <a-radio value="grid">{{ t('space.datasets.detail.material.gridView') }}</a-radio>
        <a-radio value="table">{{ t('space.datasets.detail.material.tableView') }}</a-radio>
      </a-radio-group>
    </div>

    <div v-if="viewMode === 'grid'" v-loading="loading" class="min-h-0 flex-1 overflow-y-auto">
      <a-grid :cols="4" :col-gap="16" :row-gap="16">
        <a-grid-item v-for="doc in documents" :key="doc.id">
          <div
            class="cursor-pointer rounded-xl border border-border-c bg-surface p-2 transition hover:border-brand"
            @click="emit('open', String(doc.id))"
          >
            <div class="relative h-[92px] w-full overflow-hidden rounded-lg bg-surface-2">
              <img
                v-if="doc.frame_url"
                :src="doc.frame_url"
                :alt="doc.name"
                class="h-full w-full object-cover"
              />
              <div v-else class="flex h-full w-full items-center justify-center bg-brand-soft">
                <icon-font :type="mediaIcon(doc.media_type)" />
              </div>
              <span
                v-if="doc.media_type === 'video'"
                class="absolute right-1 top-1 rounded bg-black/55 px-1.5 py-0.5 text-[10px] font-medium text-white"
              >
                {{ t('space.datasets.detail.material.videoBadge') }}
              </span>
            </div>
            <div class="mt-2 flex items-center justify-between gap-1">
              <a-tag
                class="rounded-full text-xs"
                :class="doc.status === 'completed' ? 'bg-emerald-50 text-emerald-700' : 'bg-amber-50 text-amber-700'"
              >
                {{ statusText(doc.status) }}
              </a-tag>
              <a-tag
                v-if="(doc as Record<string, unknown>).source_outdated"
                class="rounded-full border border-[var(--aicss-warning)] bg-[var(--aicss-warning-soft)] text-xs text-[var(--aicss-warning)]"
                data-test="source-outdated-badge"
              >
                {{ t('space.datasets.detail.material.sourceOutdatedShort') }}
              </a-tag>
            </div>
            <p class="mt-1 line-clamp-1 break-all text-sm font-medium text-text">{{ doc.name }}</p>
            <p class="mt-1 text-xs text-muted">
              {{ doc.character_count }} · {{ formatTimestampDate(Number(doc.created_at)) }}
            </p>
          </div>
        </a-grid-item>
      </a-grid>
      <a-empty v-if="!loading && documents.length === 0" class="py-16">
        <template #description>{{ t('space.datasets.detail.material.empty') }}</template>
      </a-empty>
    </div>

    <a-table
      v-else
      row-key="id"
      :loading="loading"
      :data="documents"
      :pagination="paginationConfig"
      @row-click="(row: Record<string, unknown>) => emit('open', String(row.id))"
    >
      <template #columns>
        <a-table-column :title="t('space.datasets.documents.columns.document')" data-index="name">
          <template #cell="{ record }">
            <span>{{ record.name }}</span>
            <a-tag
              v-if="record.source_outdated"
              class="ml-1 rounded-full border border-[var(--aicss-warning)] bg-[var(--aicss-warning-soft)] text-xs text-[var(--aicss-warning)]"
              data-test="source-outdated-badge-table"
            >
              {{ t('space.datasets.detail.material.sourceOutdatedShort') }}
            </a-tag>
          </template>
        </a-table-column>
        <a-table-column :title="t('space.datasets.documents.columns.characterCount')" data-index="character_count" />
        <a-table-column :title="t('space.datasets.documents.columns.processingStatus')" data-index="status">
          <template #cell="{ record }">
            {{ processingStatusLabel(record.status) }}
          </template>
        </a-table-column>
        <a-table-column :title="t('space.datasets.documents.columns.uploadedAt')" data-index="created_at">
          <template #cell="{ record }">
            {{ formatTimestampLong(record.created_at) }}
          </template>
        </a-table-column>
      </template>
    </a-table>
  </div>
</template>