<script setup lang="ts">
/**
 * 按知识库拆分存储占用：每个库展示「独占」与「共享」两列。
 *
 * 独占 = 真正计入该库配额的字节（文件中心优先、跨库按最早引用归属）；
 * 共享 = 也被该库引用、但已计入文件中心/其他库的字节（仅展示，不重复计总量）。
 */
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import AppModal from '@/shared/components/AppModal.vue'
import AppPagination from '@/shared/components/AppPagination.vue'
import AppButton from '@/shared/components/AppButton.vue'
import { formatBytes } from '@/shared/utils/format-bytes'
import { usePagination } from '@/shared/hooks/use-pagination'
import { listStorageKnowledgeBases } from '@/shared/services/storage-usage'
import type { StorageKnowledgeBaseUsageItem } from '@/shared/models/storage-usage'

const props = defineProps<{ visible: boolean }>()
const emit = defineEmits<{ (e: 'update:visible', value: boolean): void }>()

const { t } = useI18n()

const items = ref<StorageKnowledgeBaseUsageItem[]>([])
const total = ref(0)
const loading = ref(false)
const failed = ref(false)
const page = ref(1)
const pageSize = ref(20)
const searchWord = ref('')

async function load() {
  loading.value = true
  failed.value = false
  try {
    const resp = await listStorageKnowledgeBases({
      page: page.value,
      page_size: pageSize.value,
      search_word: searchWord.value.trim(),
    })
    items.value = resp.data?.items || []
    total.value = Number(resp.data?.total || 0)
  } catch {
    failed.value = true
    items.value = []
    total.value = 0
  } finally {
    loading.value = false
  }
}

const { onPageChange, onPageSizeChange } = usePagination({
  page,
  pageSize,
  total,
  reload: load,
})

const applySearch = () => {
  page.value = 1
  void load()
}

watch(
  () => props.visible,
  (visible) => {
    if (visible) {
      page.value = 1
      searchWord.value = ''
      void load()
    }
  },
)
</script>

<template>
  <AppModal
    :visible="visible"
    :title="t('storageUsage.knowledgeDetail.title')"
    width="760px"
    hide-footer
    @update:visible="emit('update:visible', $event)"
  >
    <p class="mb-3 text-xs leading-5 text-muted">
      {{ t('storageUsage.knowledgeDetail.description') }}
    </p>

    <div class="mb-2 flex items-center gap-2">
      <a-input
        v-model="searchWord"
        allow-clear
        size="small"
        :placeholder="t('storageUsage.knowledgeDetail.searchPlaceholder')"
        @press-enter="applySearch"
        @clear="applySearch"
      />
      <AppButton variant="secondary" size="mini" :loading="loading" @click="applySearch">
        {{ t('storageUsage.knowledgeDetail.search') }}
      </AppButton>
    </div>

    <div
      v-if="items.length"
      class="storage-kb-list flex flex-col divide-y divide-border-c/60"
    >
      <div
        class="grid grid-cols-[minmax(0,1fr)_84px_84px] sm:grid-cols-[minmax(0,1fr)_110px_110px] gap-3 py-2 text-[11px] font-semibold text-muted"
      >
        <span>{{ t('storageUsage.knowledgeDetail.columns.name') }}</span>
        <span class="text-right">{{ t('storageUsage.knowledgeDetail.columns.exclusive') }}</span>
        <span class="text-right">{{ t('storageUsage.knowledgeDetail.columns.shared') }}</span>
      </div>
      <div
        v-for="item in items"
        :key="item.id"
        class="grid grid-cols-[minmax(0,1fr)_84px_84px] sm:grid-cols-[minmax(0,1fr)_110px_110px] items-center gap-3 py-2.5 text-xs"
      >
        <div class="min-w-0">
          <div class="truncate font-medium text-text">{{ item.name }}</div>
          <div class="mt-0.5 text-[11px] text-muted">
            {{
              t('storageUsage.knowledgeDetail.fileCount', {
                count: item.cloud_file_count + item.shared_file_count,
              })
            }}
            <template v-if="item.local_bytes > 0">
              · {{ t('storageUsage.knowledgeDetail.localBytes', { size: formatBytes(item.local_bytes) }) }}
            </template>
          </div>
        </div>
        <span class="text-right font-medium text-text">
          {{ formatBytes(item.cloud_bytes) }}
        </span>
        <span class="text-right text-muted">
          <template v-if="item.shared_bytes > 0">
            {{ formatBytes(item.shared_bytes) }}
          </template>
          <template v-else>—</template>
        </span>
      </div>
    </div>

    <div v-else-if="failed" class="py-8 text-center text-xs text-muted">
      {{ t('storageUsage.knowledgeDetail.loadFailed') }}
    </div>
    <div v-else-if="loading" class="py-8 text-center text-xs text-muted">
      {{ t('storageUsage.loading') }}
    </div>
    <div v-else class="py-8 text-center text-xs text-muted">
      {{ t('storageUsage.knowledgeDetail.empty') }}
    </div>

    <p v-if="items.length" class="mt-3 text-[11px] leading-4 text-muted">
      {{ t('storageUsage.knowledgeDetail.sharedHint') }}
    </p>

    <div class="mt-4 flex items-center justify-between gap-3">
      <AppPagination
        :total="total"
        :current="page"
        :page-size="pageSize"
        size="mini"
        align="start"
        :show-total="false"
        @change="onPageChange"
        @page-size-change="onPageSizeChange"
      />
      <AppButton variant="text" size="small" @click="emit('update:visible', false)">
        {{ t('common.actions.close') }}
      </AppButton>
    </div>
  </AppModal>
</template>
