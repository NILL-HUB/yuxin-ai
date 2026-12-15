<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Message } from '@arco-design/web-vue'
import {
  useGetKnowledgeDocument,
  useGetKnowledgeSegmentsWithPage,
} from '@/user/hooks/use-knowledge-base'
import {
  attachDocumentTag,
  createKnowledgeTag,
  deleteKnowledgeDocument,
  detachDocumentTag,
  getPartitions,
  listDocumentTags,
  listKnowledgeTags,
  reparseKnowledgeDocument,
  triggerDocumentL2,
  updateKnowledgeDocument,
} from '@/shared/services/knowledge-base'
import { getErrorMessage } from '@/shared/utils/error'
import {
  notifyRecycleDeleteReceipt,
  type RecycleDeleteReceipt,
} from '@/shared/utils/recycle-delete-feedback'
import TimelineEditorModal from './TimelineEditorModal.vue'
import MarkdownContent from '@/shared/components/markdown/MarkdownContent.vue'

const props = defineProps<{
  knowledgeBaseId: string
  documentId: string | null
  visible: boolean
}>()
const emit = defineEmits<{
  (e: 'update:visible', v: boolean): void
  (e: 'deleted'): void
  (e: 'updated'): void
}>()
const { t } = useI18n()

const { loading: docLoading, document, loadDocument } = useGetKnowledgeDocument()
const { loading: segLoading, segments, loadSegments } = useGetKnowledgeSegmentsWithPage()
const l2Loading = ref(false)
const reparseLoading = ref(false)
const deleteLoading = ref(false)
const editorVisible = ref(false)
const canReassemble = computed(() => document.value.media_type === 'video')
// 与后端 reparse_document 契约一致：仅失败/排队丢失的素材可重新解析
const canReparse = computed(() =>
  ['error', 'waiting'].includes(String(document.value.status || '').toLowerCase()),
)
// 解析状态必须显示语义化中文，不能把 completed/pending 等后端枚举直接丢给用户
const statusLabel = computed(() => {
  const raw = String(document.value?.status || 'pending')
  const key = `space.datasets.documents.statuses.${raw}`
  const label = t(key)
  return label === key ? raw : label
})

const partitions = ref<Array<{ id: string; name: string; parent_id?: string }>>([])
const editName = ref('')
const selectedPartitionId = ref('')
const savingBasic = ref(false)
const documentTags = ref<Array<{ id: string; name: string }>>([])
const availableTags = ref<Array<{ id: string; name: string }>>([])
const newTagName = ref('')
const tagBusy = ref(false)

const loadMeta = async (docId: string) => {
  if (!props.knowledgeBaseId) return
  try {
    const resp = await getPartitions(props.knowledgeBaseId)
    partitions.value = (resp.data || []) as Array<{ id: string; name: string; parent_id?: string }>
  } catch {
    partitions.value = []
  }
  try {
    const resp = await listDocumentTags(props.knowledgeBaseId, docId)
    documentTags.value = (resp.data || []) as Array<{ id: string; name: string }>
  } catch {
    documentTags.value = []
  }
  try {
    const resp = await listKnowledgeTags()
    availableTags.value = (resp.data || []) as Array<{ id: string; name: string }>
  } catch {
    availableTags.value = []
  }
}

watch(
  () => [props.visible, props.documentId] as const,
  async ([visible, docId]) => {
    if (!visible || !docId || !props.knowledgeBaseId) return
    await loadDocument(props.knowledgeBaseId, docId)
    void loadSegments(props.knowledgeBaseId, docId, true)
    editName.value = String((document.value as Record<string, unknown>)?.name || '')
    selectedPartitionId.value = String(
      (document.value as Record<string, unknown>)?.partition_id || '',
    )
    void loadMeta(docId)
  },
  { immediate: true },
)

const handleSaveBasic = async () => {
  if (!props.documentId) return
  const name = editName.value.trim()
  if (!name) {
    Message.warning(t('space.datasets.detail.material.renamePlaceholder'))
    return
  }
  savingBasic.value = true
  try {
    await updateKnowledgeDocument(props.knowledgeBaseId, props.documentId, {
      name,
      partition_id: selectedPartitionId.value || null,
    })
    Message.success(t('space.datasets.detail.material.updateSuccess'))
    await loadDocument(props.knowledgeBaseId, props.documentId)
    emit('updated')
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.detail.material.updateFailed')))
  } finally {
    savingBasic.value = false
  }
}

const handleAddTag = async (value: unknown) => {
  if (!props.documentId) return
  const tagId = String(value ?? '').trim()
  if (!tagId) return
  tagBusy.value = true
  try {
    await attachDocumentTag(props.knowledgeBaseId, props.documentId, tagId)
    await loadMeta(props.documentId)
    Message.success(t('space.datasets.detail.material.tagAdded'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.detail.material.tagFailed')))
  } finally {
    tagBusy.value = false
  }
}

const handleCreateTag = async () => {
  if (!props.documentId) return
  const name = newTagName.value.trim()
  if (!name) return
  tagBusy.value = true
  try {
    const resp = await createKnowledgeTag(name)
    const created = resp.data as { id: string; name: string }
    await attachDocumentTag(props.knowledgeBaseId, props.documentId, created.id)
    newTagName.value = ''
    await loadMeta(props.documentId)
    Message.success(t('space.datasets.detail.material.tagAdded'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.detail.material.tagFailed')))
  } finally {
    tagBusy.value = false
  }
}

const handleRemoveTag = async (tagId: string) => {
  if (!props.documentId) return
  tagBusy.value = true
  try {
    await detachDocumentTag(props.knowledgeBaseId, props.documentId, tagId)
    await loadMeta(props.documentId)
    Message.success(t('space.datasets.detail.material.tagRemoved'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.detail.material.tagFailed')))
  } finally {
    tagBusy.value = false
  }
}

const handleTriggerL2 = async () => {
  if (!props.documentId) return
  l2Loading.value = true
  try {
    await triggerDocumentL2(props.knowledgeBaseId, props.documentId)
    Message.success(t('space.datasets.detail.material.l2Triggered'))
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.detail.material.l2Failed')))
  } finally {
    l2Loading.value = false
  }
}

const handleReparse = async () => {
  if (!props.documentId) return
  reparseLoading.value = true
  try {
    await reparseKnowledgeDocument(props.knowledgeBaseId, props.documentId)
    Message.success(t('space.datasets.documents.reparseSubmitted'))
    emit('updated')
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.documents.reparseFailed')))
  } finally {
    reparseLoading.value = false
  }
}

const handleDelete = async () => {
  if (!props.documentId) return
  deleteLoading.value = true
  try {
    const resp = await deleteKnowledgeDocument(props.knowledgeBaseId, props.documentId)
    notifyRecycleDeleteReceipt(t, resp.data as RecycleDeleteReceipt)
    emit('deleted')
    emit('update:visible', false)
  } catch (error) {
    Message.error(getErrorMessage(error, t('space.datasets.detail.material.deleteFailed')))
  } finally {
    deleteLoading.value = false
  }
}

// 片段 start_sec/end_sec 在契约里可选（见 GetKnowledgeSegmentsWithPageResponse），空值按 0 展示
const formatTime = (sec?: number) => {
  const total = Math.max(0, Math.floor(Number(sec) || 0))
  const m = Math.floor(total / 60)
    .toString()
    .padStart(2, '0')
  const s = (total % 60).toString().padStart(2, '0')
  return `${m}:${s}`
}
</script>

<template>
  <a-drawer :visible="visible" :width="480" :footer="false" @cancel="emit('update:visible', false)">
    <template #title>
      <span class="text-base font-semibold text-text">{{ document.name || '' }}</span>
    </template>

    <div class="flex flex-col gap-4">
      <div
        v-if="document.media_type === 'video' && document.playback_url"
        class="overflow-hidden rounded-xl border border-border-c bg-black"
      >
        <video :src="document.playback_url" controls playsinline class="aspect-video w-full" />
      </div>

      <div v-loading="docLoading" class="space-y-2 rounded-xl border border-border-c bg-surface-2 p-4">
        <p class="text-sm text-text-2">
          {{ t('space.datasets.detail.material.status') }}:
          <a-tag>{{ statusLabel }}</a-tag>
        </p>
        <p class="text-sm text-text-2">
          {{ t('space.datasets.detail.material.segmentCount') }}: {{ document.segment_count ?? 0 }}
        </p>
        <p class="text-sm text-text-2">
          {{ t('space.datasets.detail.material.characterCount') }}: {{ document.character_count ?? 0 }}
        </p>
      </div>

      <div class="space-y-3 rounded-xl border border-border-c bg-surface p-4">
        <div class="flex items-center gap-2">
          <span class="w-20 shrink-0 text-xs text-muted">{{ t('space.datasets.detail.material.rename') }}</span>
          <a-input v-model="editName" size="small" :placeholder="t('space.datasets.detail.material.renamePlaceholder')" />
        </div>
        <div class="flex items-center gap-2">
          <span class="w-20 shrink-0 text-xs text-muted">{{ t('space.datasets.detail.material.movePartition') }}</span>
          <a-select v-model="selectedPartitionId" size="small" class="flex-1">
            <a-option value="">{{ t('space.datasets.documents.noPartition') }}</a-option>
            <a-option v-for="part in partitions" :key="part.id" :value="part.id">
              {{ part.parent_id ? '↳ ' : '' }}{{ part.name }}
            </a-option>
          </a-select>
        </div>
        <div class="flex justify-end">
          <a-button size="small" type="primary" :loading="savingBasic" @click="handleSaveBasic">
            {{ t('space.datasets.detail.material.save') }}
          </a-button>
        </div>

        <div class="space-y-2 border-t border-border-c pt-3">
          <p class="text-xs font-medium text-text-2">{{ t('space.datasets.detail.material.tags') }}</p>
          <div class="flex flex-wrap gap-1.5">
            <a-tag
              v-for="tag in documentTags"
              :key="tag.id"
              closable
              @close="handleRemoveTag(tag.id)"
            >
              {{ tag.name }}
            </a-tag>
            <span v-if="documentTags.length === 0" class="text-xs text-muted">
              {{ t('space.datasets.detail.material.noTags') }}
            </span>
          </div>
          <div class="flex gap-2">
            <a-select
              size="small"
              class="flex-1"
              :placeholder="t('space.datasets.detail.material.addTag')"
              :loading="tagBusy"
              @change="handleAddTag"
            >
              <a-option
                v-for="tag in availableTags.filter((item) => !documentTags.some((t) => t.id === item.id))"
                :key="tag.id"
                :value="tag.id"
              >
                {{ tag.name }}
              </a-option>
            </a-select>
            <a-input
              v-model="newTagName"
              size="small"
              class="w-[120px]"
              :placeholder="t('space.datasets.detail.material.newTagPlaceholder')"
            />
            <a-button size="small" :loading="tagBusy" @click="handleCreateTag">
              {{ t('space.datasets.detail.material.createTag') }}
            </a-button>
          </div>
        </div>
      </div>

      <div class="flex gap-2">
        <a-button v-if="canReparse" size="small" :loading="reparseLoading" @click="handleReparse">
          {{ t('space.datasets.documents.reparse') }}
        </a-button>
        <a-button type="primary" size="small" :loading="l2Loading" @click="handleTriggerL2">
          {{ t('space.datasets.detail.material.triggerL2') }}
        </a-button>
        <a-button
          v-if="canReassemble"
          size="small"
          data-test="open-reassemble"
          @click="editorVisible = true"
        >
          {{ t('space.datasets.detail.material.reassemble') }}
        </a-button>
        <a-button size="small" status="danger" :loading="deleteLoading" @click="handleDelete">
          {{ t('space.datasets.detail.material.delete') }}
        </a-button>
      </div>

      <div class="space-y-2">
        <a-skeleton v-if="segLoading" :animation="true" />
        <template v-else>
          <div
            v-for="seg in segments"
            :key="seg.id"
            class="flex gap-3 rounded-lg border border-border-c bg-surface p-3"
          >
            <img
              v-if="seg.frame_url"
              :src="seg.frame_url"
              class="h-16 w-24 shrink-0 rounded object-cover"
              alt=""
            />
            <div class="min-w-0 flex-1">
              <p v-if="seg.start_sec && seg.start_sec > 0" class="text-xs text-muted">
                {{ formatTime(seg.start_sec) }} ~ {{ formatTime(seg.end_sec) }}
              </p>
              <div class="max-h-[63px] overflow-hidden">
                <MarkdownContent :content="seg.content" variant="compact" class="text-sm text-text-2" />
              </div>
              <p class="mt-1 text-xs text-muted">#{{ seg.position }}</p>
            </div>
          </div>
          <a-empty v-if="segments.length === 0">
            <template #description>{{ t('space.datasets.detail.material.noSegments') }}</template>
          </a-empty>
        </template>
      </div>
    </div>

    <timeline-editor-modal
      v-model:visible="editorVisible"
      :knowledge-base-id="knowledgeBaseId"
      :document-id="String(documentId || '')"
    />
  </a-drawer>
</template>